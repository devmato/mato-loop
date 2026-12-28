from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from mato_loop_backend.providers.adaptive_config import direct_chat_target, model_reasoning_profile
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.realtime.transport import RealtimeEndpoint
from mato_loop_backend.settings.models import (
    AiSettingsBase,
    LlmProviderConfig,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ReasoningEffort,
    TrustLevel,
    effective_model_trust,
)

ADAPTER_TYPES = frozenset({"azure-openai-realtime", "openai-realtime"})
INTERNAL_ADAPTER_TYPE = "internal-realtime"
OPENAI_API_BASE = "https://api.openai.com/v1"
# Only conversational models: the same prefixes also cover transcription and translation.
OpenAIVoiceKind = Literal["live", "realtime"]
OPENAI_VOICE_KINDS: dict[str, OpenAIVoiceKind] = {
    "gpt-live-1": "live",
    "gpt-live-1.1": "live",
    "gpt-live-1.2": "live",
    "gpt-realtime": "realtime",
    "gpt-realtime-2025-08-28": "realtime",
    "gpt-realtime-mini": "realtime",
    "gpt-realtime-mini-2025-12-15": "realtime",
    "gpt-realtime-1.5": "realtime",
    "gpt-realtime-2": "realtime",
    "gpt-realtime-2.1": "realtime",
    "gpt-realtime-2.1-mini": "realtime",
}

InternalTarget = tuple[ModelConfig, LlmProviderConfig]


def is_openai_voice_provider(provider: LlmProviderConfig) -> bool:
    return (
        provider.adapter_type == "openai-compatible"
        and str(provider.config.get("base_url", "")).rstrip("/") == OPENAI_API_BASE
        and provider.config.get("api_type", "chat_completions") in ("chat_completions", "responses")
    )


def openai_voice_kind(provider: LlmProviderConfig, model_id: str) -> OpenAIVoiceKind | None:
    return OPENAI_VOICE_KINDS.get(model_id) if is_openai_voice_provider(provider) else None


def is_live_model(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    return model.provider_id == provider.id and openai_voice_kind(provider, model.model_id) == "live"


class LiveVoiceConfig(BaseModel, extra="forbid"):
    chat_model_id: UUID | None = Field(default=None, alias="chatModelId")


class InternalVoiceConfig(BaseModel, extra="forbid"):
    asr_model_id: UUID
    chat_model_id: UUID
    reasoning_effort: ReasoningEffort | None = None
    tts_model_id: UUID
    voice: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@dataclass(frozen=True, slots=True)
class ResolvedVoiceStack:
    # Live delegates to one chat target; a chained stack binds ASR, chat and TTS.
    targets: tuple[InternalTarget] | tuple[InternalTarget, InternalTarget, InternalTarget]
    voice: str
    trust: TrustLevel
    reasoning_effort: ReasoningEffort | None = None


def _internal_target(
    settings: AiSettingsBase,
    owner_id: UUID | None,
    model_id: UUID,
    capability: ModelCapability,
) -> InternalTarget | None:
    from mato_loop_backend.providers.adapters import PROVIDER_ADAPTERS
    from mato_loop_backend.providers.media import voice_target_supports

    model = next((item for item in settings.models if item.id == model_id), None)
    if model is None:
        return None
    target_provider = next((item for item in settings.providers if item.id == model.provider_id), None)
    if target_provider is None or target_provider.owner_id not in {None, owner_id}:
        return None

    if capability == ModelCapability.CHAT:
        adapter = PROVIDER_ADAPTERS.get(target_provider.adapter_type)
        if adapter is None or not (model.supports_tools and model.supports_streaming and direct_chat_target(target_provider, model)):
            return None
        try:
            if adapter.api_type(target_provider, model) not in {"chat_completions", "responses"}:
                return None
        except ProviderError:
            return None
    elif not voice_target_supports(model, target_provider, capability):
        return None
    return model, target_provider


def live_chat_target(
    settings: AiSettingsBase, provider: LlmProviderConfig, model: ModelConfig,
) -> InternalTarget | None:
    if not is_live_model(provider, model) or model.capabilities != {ModelCapability.REALTIME_AUDIO}:
        return None
    try:
        chat_id = LiveVoiceConfig.model_validate(model.config).chat_model_id
    except ValidationError:
        return None
    if chat_id is None or chat_id == model.id:
        return None
    target = _internal_target(settings, provider.owner_id, chat_id, ModelCapability.CHAT)
    if target is None or openai_voice_kind(target[1], target[0].model_id):
        return None
    return target


def resolve_internal_stack(
    settings: AiSettingsBase, provider: LlmProviderConfig, model: ModelConfig,
) -> ResolvedVoiceStack | None:
    """Resolve the exact ASR, chat and TTS models without using any defaults."""
    if (
        provider.adapter_type != INTERNAL_ADAPTER_TYPE
        or provider.credential_id is not None
        or model.provider_id != provider.id
        or model.capabilities != {ModelCapability.REALTIME_AUDIO}
    ):
        return None
    try:
        config = InternalVoiceConfig.model_validate(model.config)
    except ValidationError:
        return None

    asr = _internal_target(settings, provider.owner_id, config.asr_model_id, ModelCapability.AUDIO_TRANSCRIPTION)
    chat = _internal_target(settings, provider.owner_id, config.chat_model_id, ModelCapability.CHAT)
    tts = _internal_target(settings, provider.owner_id, config.tts_model_id, ModelCapability.SPEECH_GENERATION)
    if asr is None or chat is None or tts is None:
        return None
    if config.reasoning_effort is not None:
        profile = model_reasoning_profile(chat[1], chat[0])
        if not profile or config.reasoning_effort not in profile.options:
            return None
    voices = tts[0].discovery_metadata.get("speech_voices")
    if isinstance(voices, list) and config.voice not in voices:
        return None
    targets = asr, chat, tts
    private = provider.trust_level == TrustLevel.PRIVATE and all(
        effective_model_trust(owner, target) == TrustLevel.PRIVATE for target, owner in targets
    )
    return ResolvedVoiceStack(targets, config.voice, TrustLevel.PRIVATE if private else TrustLevel.PUBLIC, config.reasoning_effort)


def endpoint_for(adapter_type: str, base_url: str) -> RealtimeEndpoint:
    if adapter_type == "azure-openai-realtime":
        base_url = base_url.rstrip("/")
        if not base_url.removeprefix("https://").partition("/")[1]:
            base_url += "/openai/v1"
        return RealtimeEndpoint(base_url, "azure-openai-realtime")
    if adapter_type == "openai-realtime":
        return RealtimeEndpoint(base_url, "openai-realtime")
    raise ProviderError("Unsupported Realtime adapter", code="provider.configurationInvalid")


def supports_classic_realtime(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    if model.provider_id != provider.id or not model.supports_tools:
        return False
    if provider.adapter_type in ADAPTER_TYPES:
        # Deployment names remain opaque on Azure and compatible services.
        return not (
            provider.adapter_type == "openai-realtime" and OPENAI_VOICE_KINDS.get(model.model_id) == "live"
            and str(provider.config.get("base_url", "")).rstrip("/") == OPENAI_API_BASE
        )
    return openai_voice_kind(provider, model.model_id) == "realtime"


def endpoint_for_model(provider: LlmProviderConfig, model: ModelConfig) -> RealtimeEndpoint:
    if not supports_classic_realtime(provider, model):
        raise ProviderError("Unsupported Realtime model", code="provider.configurationInvalid")
    if provider.adapter_type == "openai-compatible":
        return endpoint_for("openai-realtime", OPENAI_API_BASE)
    return endpoint_for(provider.adapter_type, str(provider.config.get("base_url", "")))


def realtime_models(
    settings: AiSettingsBase, selected_id: UUID | None = None,
) -> Iterator[tuple[ModelConfig, LlmProviderConfig, ResolvedVoiceStack | None]]:
    providers = {item.id: item for item in settings.providers if item.enabled}
    for model in settings.models:
        if selected_id is not None and model.id != selected_id:
            continue
        if not model.enabled or model.availability == ModelAvailability.MISSING:
            continue
        provider = providers.get(model.provider_id)
        if provider is None or ModelCapability.REALTIME_AUDIO not in model.capabilities:
            continue
        if provider.adapter_type == INTERNAL_ADAPTER_TYPE:
            if stack := resolve_internal_stack(settings, provider, model):
                yield model, provider, stack
        elif provider.credential_id is not None:
            if supports_classic_realtime(provider, model):
                yield model, provider, None
            elif chat := live_chat_target(settings, provider, model):
                trust = effective_model_trust(provider, model)
                if effective_model_trust(chat[1], chat[0]) != TrustLevel.PRIVATE:
                    trust = TrustLevel.PUBLIC
                yield model, provider, ResolvedVoiceStack((chat,), model.realtime_voice, trust)

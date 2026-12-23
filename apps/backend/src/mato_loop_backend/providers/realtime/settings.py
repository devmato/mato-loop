from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints, ValidationError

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

InternalTarget = tuple[ModelConfig, LlmProviderConfig]


class InternalVoiceConfig(BaseModel, extra="forbid"):
    asr_model_id: UUID
    chat_model_id: UUID
    reasoning_effort: ReasoningEffort | None = None
    tts_model_id: UUID
    voice: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@dataclass(frozen=True, slots=True)
class ResolvedVoiceStack:
    targets: tuple[InternalTarget, InternalTarget, InternalTarget]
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
        elif provider.adapter_type in ADAPTER_TYPES and provider.credential_id is not None and model.supports_tools:
            yield model, provider, None

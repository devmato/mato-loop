from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.error_contract import describe_error
from mato_loop_backend.models import UserAccount
from mato_loop_backend.providers.adapters import ApiType, quota_fetcher, supports_native_media
from mato_loop_backend.providers.adaptive_config import (
    AdaptiveRoutes,
    adaptive_target,
    adaptive_trust,
    model_reasoning_profile,
)
from mato_loop_backend.providers.anthropic import BASE_URL as ANTHROPIC_BASE_URL
from mato_loop_backend.providers.azure_speech import validate_endpoint
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex.oauth import (
    CodexOAuthError,
    exchange_code,
    oauth_manager,
    poll_device_code,
)
from mato_loop_backend.providers.media import media_model_available
from mato_loop_backend.providers.minimax.models import MINIMAX_URLS, same_account_endpoint
from mato_loop_backend.providers.quota import (
    ProviderQuota,
    QuotaConnection,
    load_quota,
    publish_quota_change,
    visible_quota_connection,
)
from mato_loop_backend.providers.realtime.settings import (
    ADAPTER_TYPES,
    INTERNAL_ADAPTER_TYPE,
    OPENAI_API_BASE,
    OPENAI_VOICE_KINDS,
    InternalVoiceConfig,
    LiveVoiceConfig,
    endpoint_for,
    is_live_model,
    is_openai_voice_provider,
    openai_voice_kind,
    realtime_models,
)
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.settings_service import (
    AiSettingsDocument,
    ProviderDiscoveryError,
    ProviderSettingsError,
    ProviderSettingsService,
    SettingsApiScope,
    available_model,
    model,
    provider,
)
from mato_loop_backend.providers.usage import UsageContext, provider_usage_metric
from mato_loop_backend.security import (
    delete_credential,
    load_credential,
    require_user,
    store_credential,
)
from mato_loop_backend.settings import (
    AiProviderSettings,
    AiSettings,
    GeneralSettings,
    SettingsStore,
    effective_model_pseudonymization,
    effective_model_trust,
)
from mato_loop_backend.settings.effective import load_effective_ai
from mato_loop_backend.settings.models import (
    AiSettingsBase,
    LlmProviderConfig,
    MemoryPolicy,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ModelInputModality,
    ReasoningEffort,
    ReasoningFallback,
    TrustLevel,
    UserAiSettings,
)

router = APIRouter(prefix="/providers", dependencies=[Depends(require_user)])
logger = logging.getLogger(__name__)
_available_model = available_model
_find_model = model
_find_provider = provider

_PROVIDER_SETTINGS_ERROR_STATUS = {
    "auth.notAuthenticated": 401,
    "auth.adminRequired": 403,
    "provider.notFound": 404,
    "provider.modelMissing": 404,
    "provider.configurationInvalid": 400,
    "provider.discoveryUnsupported": 400,
}


def _provider_settings_api_error(exc: ProviderSettingsError) -> ApiError:
    return ApiError(
        _PROVIDER_SETTINGS_ERROR_STATUS.get(exc.code, 409),
        exc.code,
        field=exc.field,
    )


async def _apply_settings(operation: Any) -> Any:
    try:
        return await operation
    except ProviderSettingsError as exc:
        raise _provider_settings_api_error(exc) from exc


def _model_reasoning_default(
    provider: LlmProviderConfig, model: ModelConfig
) -> str | None:
    profile = model_reasoning_profile(provider, model)
    effort = profile.default_effort if profile else model.reasoning_effort
    return effort.value if effort else None


def _model_reasoning_options(
    provider: LlmProviderConfig, model: ModelConfig
) -> list[str]:
    profile = model_reasoning_profile(provider, model)
    return [effort.value for effort in profile.options] if profile else []


async def _load_scoped_ai(
    db: AsyncSession,
    scope: SettingsApiScope,
    user: UserAccount | None,
    *,
    for_update: bool = False,
    mutation: bool = False,
) -> tuple[AiSettingsDocument, UUID | None]:
    return await _apply_settings(
        ProviderSettingsService.load_scoped(
            db, scope, user, for_update=for_update
        )
    )


def _to_camel(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(part.capitalize() for part in rest)


class ApiRequest(BaseModel):
    model_config = ConfigDict(
        alias_generator=_to_camel,
        populate_by_name=True,
        extra="forbid",
    )


class ModelRuntimeRequest(ApiRequest):
    realtime_voice: str = Field(default="marin", min_length=1, max_length=100)
    realtime_transcription_model: str = Field(default="gpt-4o-mini-transcribe", min_length=1, max_length=300)
    capabilities: set[ModelCapability] = Field(
        default_factory=lambda: {ModelCapability.CHAT}
    )
    context_window_tokens: int = Field(default=128_000, ge=2, le=10_000_000)
    use_discovered_context_window: bool = False
    context_window_mode: Literal["recommended", "maximum", "custom"] | None = None
    max_output_tokens: int | None = Field(default=None, strict=True, gt=0)
    characters_per_token: float = Field(default=4.0, gt=0, le=100)
    supports_tools: bool = True
    supports_parallel_tool_calls: bool = True
    supports_streaming: bool = True
    input_modalities: set[ModelInputModality] = Field(
        default_factory=lambda: {ModelInputModality.TEXT}
    )
    supports_image_input: bool = False
    reasoning_summary: bool = False
    reasoning_effort: ReasoningEffort | None = None
    reasoning_fallback: ReasoningFallback | None = None
    trust_level: TrustLevel | None = None
    pseudonymization_enabled: bool | None = None
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_image_capability(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        values = dict(value)
        has_legacy_image = (
            "supports_image_input" in values or "supportsImageInput" in values
        )
        if (
            "input_modalities" not in values
            and "inputModalities" not in values
            and has_legacy_image
        ):
            supports_image = values.get(
                "supports_image_input", values.get("supportsImageInput", False)
            )
            values["input_modalities"] = (
                [ModelInputModality.TEXT, ModelInputModality.IMAGE]
                if supports_image is True
                else [ModelInputModality.TEXT]
            )
        return values

    @model_validator(mode="after")
    def validate_limits(self) -> Self:
        if not self.supports_tools:
            self.supports_parallel_tool_calls = False
        self.supports_image_input = (
            ModelInputModality.IMAGE in self.input_modalities
        )
        return self


class OpenAIProviderRequest(ApiRequest):
    name: str = Field(min_length=1, max_length=160)
    base_url: HttpUrl
    api_type: ApiType = "chat_completions"
    send_image_response_format: bool = True
    api_key: str | None = None
    remove_api_key: bool = False
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT

    @model_validator(mode="after")
    def validate_base_url(self) -> Self:
        if self.base_url.username or self.base_url.password:
            raise ValueError("base_url must not contain credentials")
        if self.base_url.query or self.base_url.fragment:
            raise ValueError("base_url must not contain query or fragment")
        if self.remove_api_key and self.api_key and self.api_key.strip():
            raise ValueError("api_key and remove_api_key are mutually exclusive")
        return self


class AnthropicProviderRequest(OpenAIProviderRequest):
    base_url: HttpUrl = HttpUrl(ANTHROPIC_BASE_URL)


class GitHubCopilotProviderRequest(ApiRequest):
    name: str = Field(min_length=1, max_length=160)
    api_key: str | None = Field(default=None, max_length=1024)
    remove_api_key: bool = False
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT
    websocket_enabled: bool | None = None

    @model_validator(mode="after")
    def validate_token(self) -> Self:
        token = (self.api_key or "").strip()
        if token and (self.remove_api_key or not token.isascii() or not token.replace("_", "").isalnum()):
            raise ValueError("Invalid GitHub Copilot token options")
        return self


class LemonadeProviderRequest(ApiRequest):
    name: str = Field(min_length=1, max_length=160)
    base_url: HttpUrl
    api_key: str | None = None
    remove_api_key: bool = False
    trust_level: TrustLevel = TrustLevel.PRIVATE
    pseudonymization_enabled: bool = False
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT

    @model_validator(mode="after")
    def validate_base_url(self) -> Self:
        if self.base_url.username or self.base_url.password:
            raise ValueError("base_url must not contain credentials")
        if self.base_url.query or self.base_url.fragment:
            raise ValueError("base_url must not contain query or fragment")
        if self.remove_api_key and self.api_key and self.api_key.strip():
            raise ValueError("api_key and remove_api_key are mutually exclusive")
        return self


class AzureSpeechProviderRequest(LemonadeProviderRequest):
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True

    @model_validator(mode="after")
    def validate_azure_endpoint(self) -> Self:
        validate_endpoint(self.base_url)
        return self


class RealtimeProviderRequest(LemonadeProviderRequest):
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True


class VirtualProviderRequest(ApiRequest):
    enabled: bool | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT


class ModelRequest(ModelRuntimeRequest):
    model_id: str = Field(min_length=1, max_length=300)
    name: str | None = Field(default=None, max_length=300)
    enabled: bool | None = None
    config: LiveVoiceConfig | None = None

    def settings_values(self, *, update: bool = False) -> dict[str, Any]:
        exclude = {"enabled", "config"}
        if self.context_window_mode is None:
            exclude.add("context_window_mode")
        values = self.model_dump(exclude=exclude, exclude_unset=update)
        if self.config is not None:
            values["config"] = self.config.model_dump(mode="json", by_alias=True, exclude_none=True)
        return values


class AdaptiveModelRequest(ApiRequest):
    model_id: str = Field(min_length=1, max_length=300)
    name: str | None = Field(default=None, max_length=300)
    enabled: bool | None = None
    config: AdaptiveRoutes

    def settings_values(self, *, update: bool = False) -> dict[str, Any]:
        exclude = {"enabled"}
        if update and "name" not in self.model_fields_set:
            exclude.add("name")
        return self.model_dump(mode="json", exclude=exclude)


class InternalRealtimeModelRequest(InternalVoiceConfig, ApiRequest):
    enabled: bool | None = None
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

    def bindings(self) -> InternalVoiceConfig:
        return InternalVoiceConfig.model_validate(self.model_dump(exclude={"name", "enabled"}))


class EnabledRequest(ApiRequest):
    enabled: bool


class MemoryPolicyRequest(ApiRequest):
    memory_policy: MemoryPolicy


ProviderName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ProviderPolicyRequest(ApiRequest):
    trust_level: TrustLevel
    pseudonymization_enabled: bool
    memory_policy: MemoryPolicy
    name: ProviderName | None = None
    websocket_enabled: bool | None = None


class CodexLoginRequest(ApiRequest):
    provider_id: UUID | None = None
    name: ProviderName = "ChatGPT Codex"
    trust_level: TrustLevel = TrustLevel.PUBLIC
    pseudonymization_enabled: bool = True
    memory_policy: MemoryPolicy = MemoryPolicy.INHERIT
    websocket_enabled: bool = True


def _provider(settings: AiSettingsBase, provider_id: UUID) -> LlmProviderConfig:
    try:
        return _find_provider(settings, provider_id)
    except ProviderSettingsError as exc:
        raise _provider_settings_api_error(exc) from exc


def _model(settings: AiSettingsBase, model_id: UUID) -> ModelConfig:
    try:
        return _find_model(settings, model_id)
    except ProviderSettingsError as exc:
        raise _provider_settings_api_error(exc) from exc


def _provider_config_payload(config: dict[str, Any]) -> dict[str, Any]:
    aliases = {
        "base_url": "baseUrl",
        "api_type": "apiType",
        "send_image_response_format": "sendImageResponseFormat",
    }
    return {aliases.get(key, key): value for key, value in config.items()}


def _model_config_payload(provider: LlmProviderConfig, model: ModelConfig) -> dict[str, Any]:
    if is_live_model(provider, model):
        return {"config": {"chatModelId": model.config.get("chatModelId")}}
    if provider.adapter_type == "adaptive":
        return {"config": model.config}
    if provider.adapter_type == INTERNAL_ADAPTER_TYPE:
        return {"config": {_to_camel(key): value for key, value in model.config.items()
                           if key in InternalVoiceConfig.model_fields}}
    return {}


def _settings_payload(
    settings: AiSettingsBase,
    *,
    include_configuration: bool = True,
    model_trust_enabled: bool = True,
    effective: AiSettingsBase | None = None,
) -> dict[str, Any]:
    from mato_loop_backend.settings.models import ModelDefaults

    providers_by_id = {provider.id: provider for provider in settings.providers}
    realtime = {model.id: stack for model, _, stack in realtime_models(effective or settings)}
    agent_models = {
        model.id for model in settings.models
        if model.supports_tools and _available_model(effective or settings, model.id, ModelCapability.CHAT)
    }
    runtime = get_runtime_config()
    websocket_allowed = {
        "openai-codex": runtime.codex_websocket_enabled,
        "github-copilot": runtime.copilot_websocket_enabled,
    }
    payload = {
        **({"modelDefaults": settings.model_dump(mode="json", by_alias=True, include=set(ModelDefaults.model_fields))} if isinstance(settings, AiSettings) else {}),
        **(
            {"personalProvidersEnabled": settings.personal_providers_enabled}
            if isinstance(settings, AiProviderSettings)
            else {}
        ),
        "providers": [
            {
                "id": str(provider.id),
                "name": provider.name,
                "adapterType": provider.adapter_type,
                "enabled": provider.enabled,
                "trustLevel": provider.trust_level.value,
                "pseudonymizationEnabled": provider.pseudonymization_enabled,
                "memoryPolicy": provider.memory_policy.value,
                **({
                    "websocketEnabled": provider.websocket_enabled,
                    "websocketAllowed": websocket_allowed[provider.adapter_type],
                } if provider.adapter_type in websocket_allowed else {}),
                "hasCredential": provider.credential_id is not None,
                "supportsAccountQuota": quota_fetcher(provider) is not None,
                "supportsUsageAccounting": provider_usage_metric(provider) is not None,
                **({"openaiVoiceKinds": OPENAI_VOICE_KINDS.copy()}
                   if include_configuration and is_openai_voice_provider(provider) else {}),
                "config": (
                    _provider_config_payload(provider.config)
                    if include_configuration and provider.adapter_type != INTERNAL_ADAPTER_TYPE
                    else {}
                ),
                "modelsLastSyncedAt": (
                    provider.models_last_synced_at.isoformat()
                    if provider.models_last_synced_at
                    else None
                ),
            }
            for provider in settings.providers
        ],
        "models": [
            {
                "id": str(model.id),
                "providerId": str(model.provider_id),
                "modelId": model.model_id,
                **(_model_config_payload(providers_by_id[model.provider_id], model) if include_configuration else {}),
                "name": model.name or model.model_id,
                "enabled": model.enabled,
                "origin": model.origin.value,
                "availability": model.availability.value,
                "agentAvailable": model.id in agent_models,
                "agentUnavailableReason": (
                    None
                    if model.id in agent_models
                    else (
                        "session.modelToolsUnavailable"
                        if ModelCapability.CHAT in model.capabilities
                        and not model.supports_tools
                        else "session.modelUnavailable"
                    )
                ),
                "lastSeenAt": model.last_seen_at.isoformat() if model.last_seen_at else None,
                "discoveryMetadata": model.discovery_metadata,
                "capabilities": sorted(item.value for item in model.capabilities),
                "realtimeVoice": model.realtime_voice,
                **({'voiceTransport': 'pcm' if realtime[model.id] else 'webrtc'} if model.id in realtime else {}),
                "realtimeTranscriptionModel": model.realtime_transcription_model,
                "executableCapabilities": sorted(
                    capability.value
                    for capability in model.capabilities
                    if capability == ModelCapability.CHAT
                    or (capability == ModelCapability.DECISION and adaptive_target(providers_by_id[model.provider_id], model))
                    or (capability == ModelCapability.REALTIME_AUDIO and model.id in realtime)
                    or media_model_available(settings, capability, model.id)
                ),
                "contextWindowTokens": model.context_window_tokens,
                "discoveredContextWindowTokens": model.discovered_context_window_tokens,
                "recommendedContextWindowTokens": model.recommended_context_window_tokens(providers_by_id[model.provider_id].adapter_type),
                "contextWindowMode": model.context_window_mode,
                "useDiscoveredContextWindow": model.use_discovered_context_window,
                "contextWindowSource": model.context_window_source,
                "maxOutputTokens": model.max_output_tokens,
                "discoveredMaxOutputTokens": model.discovered_max_output_tokens,
                "charactersPerToken": model.characters_per_token,
                "supportsTools": model.supports_tools,
                "supportsParallelToolCalls": model.supports_parallel_tool_calls,
                "supportsStreaming": model.supports_streaming,
                "inputModalities": sorted(item.value for item in model.input_modalities),
                "supportsNativeVideoAnalysis": supports_native_media(
                    providers_by_id[model.provider_id], model, ModelInputModality.VIDEO,
                ),
                "supportsNativeAudioAnalysis": supports_native_media(
                    providers_by_id[model.provider_id], model, ModelInputModality.AUDIO,
                ),
                "supportsImageInput": model.supports_image_input,
                "reasoningSummary": model.reasoning_summary,
                "reasoningFallback": model.reasoning_fallback.model_dump(mode="json") if model.reasoning_fallback else None,
                "configuredReasoningEffort": model.reasoning_effort,
                "reasoningEffort": _model_reasoning_default(
                    providers_by_id[model.provider_id], model
                ),
                "reasoningEfforts": _model_reasoning_options(
                    providers_by_id[model.provider_id], model
                ),
                "trustLevel": model.trust_level.value if model.trust_level else None,
                "adaptiveTarget": adaptive_target(providers_by_id[model.provider_id], model),
                "effectiveTrustLevel": (
                    adaptive_trust(effective or settings, providers_by_id[model.provider_id], model)
                    if providers_by_id[model.provider_id].adapter_type == "adaptive" and not effective
                    else (realtime[model.id].trust if realtime.get(model.id) else TrustLevel.PUBLIC)
                    if providers_by_id[model.provider_id].adapter_type == INTERNAL_ADAPTER_TYPE
                    or is_live_model(providers_by_id[model.provider_id], model)
                    else effective_model_trust(providers_by_id[model.provider_id], model)
                ).value if model_trust_enabled else TrustLevel.PRIVATE.value,
                "pseudonymizationEnabled": model.pseudonymization_enabled,
                "effectivePseudonymizationEnabled": effective_model_pseudonymization(
                    providers_by_id[model.provider_id], model
                ),
                "memoryPolicy": model.memory_policy.value,
            }
            for model in settings.models
        ],
    }
    return payload


async def _settings_response(
    db: AsyncSession,
    settings: AiSettingsBase,
    user_id: UUID | None = None,
    *,
    include_configuration: bool = True,
    include_available: bool = False,
) -> dict[str, Any]:
    general = await SettingsStore.load_optional(db, GeneralSettings) or GeneralSettings()
    effective = None
    if user_id is not None and isinstance(settings, UserAiSettings) and (
        include_available or any(item.adapter_type in {"adaptive", INTERNAL_ADAPTER_TYPE} for item in settings.providers)
        or any("chatModelId" in item.config for item in settings.models)
    ):
        effective = await load_effective_ai(db, user_id)
    response = _settings_payload(
        settings, include_configuration=include_configuration,
        model_trust_enabled=general.model_trust_enabled, effective=effective,
    )
    if effective is not None:
        available = _settings_payload(
            effective, include_configuration=False, model_trust_enabled=general.model_trust_enabled,
        )
        response["availableProviders"] = available["providers"]
        response["availableModels"] = available["models"]
        by_id = {model["id"]: model for model in available["models"]}
        for model in response["models"]:
            if model["id"] in by_id:
                model["effectiveTrustLevel"] = by_id[model["id"]]["effectiveTrustLevel"]
    return response


async def _save_openai_provider(
    db: AsyncSession,
    settings: AiSettingsDocument,
    payload: OpenAIProviderRequest,
    provider: LlmProviderConfig | None = None,
    owner_id: UUID | None = None,
    *,
    adapter_type: str = "openai-compatible",
) -> dict[str, Any]:
    base_url = str(payload.base_url).rstrip("/")
    config: dict[str, Any] = {"base_url": base_url}
    if adapter_type == "openai-compatible":
        if provider and provider.credential_id and not payload.remove_api_key and not (payload.api_key or "").strip():
            previous = str(provider.config.get("base_url") or "").rstrip("/")
            if previous != base_url and not same_account_endpoint(provider, base_url):
                # Only the two official MiniMax paths share a key across Messages deployments.
                if ("messages" in (provider.config.get("api_type"), payload.api_type)
                        or OPENAI_API_BASE in (previous, base_url)
                        or previous in MINIMAX_URLS or base_url in MINIMAX_URLS):
                    raise ApiError(400, "provider.configurationInvalid", field="api_key")
        config["api_type"] = payload.api_type
        send_image_response_format = (
            provider.config.get("send_image_response_format", True)
            if provider is not None and "send_image_response_format" not in payload.model_fields_set
            else payload.send_image_response_format
        )
        if not send_image_response_format:
            config["send_image_response_format"] = False
    if adapter_type == "anthropic":
        if base_url != ANTHROPIC_BASE_URL:
            raise ApiError(400, "provider.configurationInvalid", field="base_url")
        if provider is None and not (payload.api_key or "").strip():
            raise ApiError(400, "provider.notConnected", field="api_key")
    await _apply_settings(
        ProviderSettingsService.save_configured_provider(
            db,
            settings,
            adapter_type=adapter_type,
            credential_kind=f"{adapter_type}-api-key",
            name=payload.name,
            config=config,
            api_key=payload.api_key,
            remove_api_key=payload.remove_api_key,
            trust_level=payload.trust_level,
            pseudonymization_enabled=payload.pseudonymization_enabled,
            memory_policy=payload.memory_policy,
            provider_config=provider,
            owner_id=owner_id,
            load_credential=load_credential,
            store_credential=store_credential,
            delete_credential=delete_credential,
        )
    )
    return await _settings_response(db, settings, owner_id)


async def _save_media_provider(
    db: AsyncSession,
    settings: AiSettingsDocument,
    payload: LemonadeProviderRequest | AzureSpeechProviderRequest,
    provider: LlmProviderConfig | None = None,
    owner_id: UUID | None = None,
) -> dict[str, Any]:
    adapter_type = "azure-speech" if isinstance(payload, AzureSpeechProviderRequest) else "lemonade"
    await _apply_settings(
        ProviderSettingsService.save_configured_provider(
            db,
            settings,
            adapter_type=adapter_type,
            credential_kind=f"{adapter_type}-api-key",
            name=payload.name,
            config={"base_url": str(payload.base_url).rstrip("/")},
            api_key=payload.api_key,
            remove_api_key=payload.remove_api_key,
            trust_level=payload.trust_level,
            pseudonymization_enabled=payload.pseudonymization_enabled,
            memory_policy=payload.memory_policy,
            provider_config=provider,
            owner_id=owner_id,
            load_credential=load_credential,
            store_credential=store_credential,
            delete_credential=delete_credential,
        )
    )
    return await _settings_response(db, settings, owner_id)


async def _save_realtime_provider(
    db: AsyncSession,
    settings: AiSettingsDocument,
    payload: RealtimeProviderRequest,
    adapter_type: str,
    configured: LlmProviderConfig | None = None,
    owner_id: UUID | None = None,
) -> dict[str, Any]:
    try:
        endpoint = endpoint_for(adapter_type, str(payload.base_url))
        if payload.api_key:
            endpoint.headers(payload.api_key)
    except ProviderError as exc:
        raise ApiError(400, exc.code) from exc
    await _apply_settings(ProviderSettingsService.save_configured_provider(
        db, settings, adapter_type=adapter_type, credential_kind=f"{adapter_type}-api-key",
        name=payload.name, config={"base_url": endpoint.base_url},
        api_key=payload.api_key, remove_api_key=payload.remove_api_key,
        trust_level=payload.trust_level,
        pseudonymization_enabled=payload.pseudonymization_enabled,
        memory_policy=payload.memory_policy, provider_config=configured, owner_id=owner_id,
        load_credential=load_credential, store_credential=store_credential,
        delete_credential=delete_credential,
    ))
    return await _settings_response(db, settings, owner_id)


@router.post("/azure-openai-realtime", status_code=status.HTTP_201_CREATED)
@router.post("/openai-realtime", status_code=status.HTTP_201_CREATED)
async def save_realtime_provider(
    payload: RealtimeProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request,
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    adapter_type = request.url.path.rsplit("/", 1)[-1]
    result = await _save_realtime_provider(db, settings, payload, adapter_type, owner_id=owner_id)
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


async def _save_virtual_provider(
    db: AsyncSession,
    settings: AiSettingsDocument,
    payload: VirtualProviderRequest,
    owner_id: UUID | None,
    adapter_type: str,
    configured: LlmProviderConfig | None = None,
) -> dict:
    value = await _apply_settings(
        ProviderSettingsService.save_virtual_provider(
            db, settings, owner_id, adapter_type=adapter_type, provider_config=configured, **payload.model_dump(),
        )
    )
    result = await _settings_response(db, settings, owner_id)
    if configured is None:
        result["providerId"] = str(value.id)
    await db.commit()
    return result


@router.post("/internal-realtime", status_code=status.HTTP_201_CREATED)
async def save_internal_realtime_provider(
    payload: VirtualProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    return await _save_virtual_provider(db, settings, payload, owner_id, INTERNAL_ADAPTER_TYPE)


@router.put("/{provider_id}/internal-realtime")
async def update_internal_realtime_provider(
    provider_id: UUID,
    payload: VirtualProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    return await _save_virtual_provider(db, settings, payload, owner_id, INTERNAL_ADAPTER_TYPE, _provider(settings, provider_id))


@router.get("")
async def list_providers(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope | None = None,
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    if scope is None and user is not None:
        return await _settings_response(
            db,
            await load_effective_ai(db, user.id),
            user.id,
            include_configuration=False,
        )
    if scope == "personal" and user is not None and not (
        await SettingsStore.load(db, AiProviderSettings)
    ).personal_providers_enabled:
        # Keep the owner's stored configuration visible while mutations remain gated.
        settings, owner_id = await SettingsStore.load(db, UserAiSettings, user_id=user.id), user.id
    else:
        settings, owner_id = await _load_scoped_ai(db, scope or "instance", user)
    return await _settings_response(
        db,
        settings,
        owner_id,
        include_configuration=user is None or user.is_admin or scope == "personal",
        include_available=scope == "personal",
    )


@router.get("/personal-policy")
async def get_personal_provider_policy(
    _user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, bool]:
    settings = await SettingsStore.load(db, AiProviderSettings)
    return {"personalProvidersEnabled": settings.personal_providers_enabled}


@router.post("/adaptive", status_code=status.HTTP_201_CREATED)
async def save_adaptive_provider(
    payload: VirtualProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    return await _save_virtual_provider(db, settings, payload, owner_id, "adaptive")


@router.put("/{provider_id}/adaptive")
async def update_adaptive_provider(
    provider_id: UUID,
    payload: VirtualProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    return await _save_virtual_provider(db, settings, payload, owner_id, "adaptive", _provider(settings, provider_id))


@router.post("/openai-compatible", status_code=status.HTTP_201_CREATED)
async def save_openai_provider(
    payload: OpenAIProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    result = await _save_openai_provider(db, settings, payload, owner_id=owner_id)
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


@router.post("/anthropic", status_code=status.HTTP_201_CREATED)
async def save_anthropic_provider(
    payload: AnthropicProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
    result = await _save_openai_provider(db, settings, payload, owner_id=owner_id, adapter_type="anthropic")
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


async def _save_github_copilot_provider(
    db: AsyncSession,
    settings: AiSettingsDocument,
    payload: GitHubCopilotProviderRequest,
    provider: LlmProviderConfig | None = None,
    owner_id: UUID | None = None,
) -> dict:
    if provider is None and not (payload.api_key or "").strip():
        raise ApiError(400, "provider.notConnected", field="api_key")
    await _apply_settings(
        ProviderSettingsService.save_configured_provider(
            db,
            settings,
            adapter_type="github-copilot",
            credential_kind="github-copilot-api-key",
            websocket_enabled=payload.websocket_enabled,
            name=payload.name,
            config={},
            api_key=payload.api_key,
            remove_api_key=payload.remove_api_key,
            trust_level=payload.trust_level,
            pseudonymization_enabled=payload.pseudonymization_enabled,
            memory_policy=payload.memory_policy,
            provider_config=provider,
            owner_id=owner_id,
            load_credential=load_credential,
            store_credential=store_credential,
            delete_credential=delete_credential,
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.post("/github-copilot", status_code=status.HTTP_201_CREATED)
async def save_github_copilot_provider(
    payload: GitHubCopilotProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    result = await _save_github_copilot_provider(db, settings, payload, owner_id=owner_id)
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


@router.post("/lemonade", status_code=status.HTTP_201_CREATED)
async def save_lemonade_provider(
    payload: LemonadeProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    result = await _save_media_provider(db, settings, payload, owner_id=owner_id)
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


@router.post("/azure-speech", status_code=status.HTTP_201_CREATED)
async def save_azure_speech_provider(
    payload: AzureSpeechProviderRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    result = await _save_media_provider(db, settings, payload, owner_id=owner_id)
    result["providerId"] = str(settings.providers[-1].id)
    await db.commit()
    return result


@router.put("/configuration/{provider_id}")
async def update_openai_provider(
    provider_id: UUID,
    payload: (
        OpenAIProviderRequest | LemonadeProviderRequest | AzureSpeechProviderRequest
        | GitHubCopilotProviderRequest
    ),
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    provider = _provider(settings, provider_id)
    if provider.adapter_type == "github-copilot":
        if not isinstance(payload, GitHubCopilotProviderRequest):
            raise ApiError(400, "provider.configurationInvalid")
        result = await _save_github_copilot_provider(db, settings, payload, provider, owner_id)
    elif isinstance(payload, GitHubCopilotProviderRequest):
        raise ApiError(400, "provider.configurationInvalid")
    elif provider.adapter_type in ADAPTER_TYPES:
        result = await _save_realtime_provider(
            db, settings, RealtimeProviderRequest.model_validate(payload.model_dump(exclude_unset=True)),
            provider.adapter_type, provider, owner_id,
        )
    elif provider.adapter_type in {"openai-compatible", "anthropic"}:
        if not isinstance(payload, OpenAIProviderRequest):
            payload = OpenAIProviderRequest.model_validate(payload.model_dump(exclude_unset=True))
        result = await _save_openai_provider(
            db, settings, payload, provider, owner_id=owner_id, adapter_type=provider.adapter_type
        )
    elif provider.adapter_type == "lemonade":
        if type(payload) is not LemonadeProviderRequest:
            try:
                payload = LemonadeProviderRequest.model_validate(
                    payload.model_dump(exclude_unset=True)
                )
            except ValidationError as exc:
                raise ApiError(400, "provider.configurationInvalid") from exc
        result = await _save_media_provider(
            db, settings, payload, provider, owner_id=owner_id
        )
    elif provider.adapter_type == "azure-speech":
        try:
            payload = AzureSpeechProviderRequest.model_validate(
                payload.model_dump(exclude_unset=True)
            )
        except ValidationError as exc:
            raise ApiError(400, "provider.configurationInvalid") from exc
        result = await _save_media_provider(
            db, settings, payload, provider, owner_id=owner_id
        )
    else:
        raise ApiError(404, "provider.notFound")
    await db.commit()
    return result


@router.patch("/configuration/{provider_id}/enabled")
async def set_provider_enabled(
    provider_id: UUID,
    payload: EnabledRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.set_provider_enabled(
            db, settings, owner_id, provider_id, payload.enabled
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.patch("/configuration/{provider_id}/memory-policy")
async def set_provider_memory_policy(
    provider_id: UUID,
    payload: MemoryPolicyRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.set_provider_memory_policy(
            db, settings, owner_id, provider_id, payload.memory_policy
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.patch("/configuration/{provider_id}/policy")
async def set_provider_policy(
    provider_id: UUID,
    payload: ProviderPolicyRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.set_provider_policy(
            db,
            settings,
            owner_id,
            provider_id,
            trust_level=payload.trust_level,
            pseudonymization_enabled=payload.pseudonymization_enabled,
            memory_policy=payload.memory_policy,
            name=payload.name,
            websocket_enabled=payload.websocket_enabled,
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.patch("/personal-enabled")
async def set_personal_providers_enabled(
    payload: EnabledRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, _owner_id = await _load_scoped_ai(
        db, "instance", user, for_update=True, mutation=True
    )
    assert isinstance(settings, AiProviderSettings)
    await ProviderSettingsService.set_personal_providers_enabled(
        db, settings, payload.enabled
    )
    return await _settings_response(db, settings)


@router.post("/configuration/{provider_id}/models/sync")
async def sync_provider_models(
    provider_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    async def load_settings(
        for_update: bool,
    ) -> tuple[AiSettingsDocument, UUID | None]:
        return await _load_scoped_ai(
            db,
            scope,
            user,
            for_update=for_update,
            mutation=True,
        )

    try:
        settings, owner_id = await ProviderSettingsService.synchronize_models(
            db,
            provider_id,
            load_settings=load_settings,
            discover_models=ProviderService.discover_models,
            load_credential=load_credential,
        )
    except ProviderSettingsError as exc:
        raise _provider_settings_api_error(exc) from exc
    except ProviderError as exc:
        logger.warning("Provider model discovery failed: %s", exc.public_code)
        if exc.public_code == "provider.notConnected":
            status_code = 409
        elif exc.public_code in {
            "provider.discoveryUnsupported",
            "provider.configurationInvalid",
        }:
            status_code = 400
        else:
            status_code = 502
        raise ApiError(status_code, exc.public_code) from exc
    except ProviderDiscoveryError as exc:
        logger.exception("Unexpected provider model discovery failure")
        raise ApiError(502, "provider.requestFailed") from exc
    return await _settings_response(db, settings, owner_id)


@router.post("/configuration/{provider_id}/models", status_code=status.HTTP_201_CREATED)
async def create_manual_model(
    provider_id: UUID,
    payload: ModelRequest | AdaptiveModelRequest | InternalRealtimeModelRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    if isinstance(payload, InternalRealtimeModelRequest):
        provider = _provider(settings, provider_id)
        await _apply_settings(ProviderSettingsService.save_internal_realtime_model(
            db, settings, owner_id, provider_config=provider, name=payload.name, config=payload.bindings(),
            enabled=payload.enabled,
        ))
        return await _settings_response(db, settings, owner_id)
    values = payload.settings_values()
    if isinstance(payload, ModelRequest) and "capabilities" not in payload.model_fields_set:
        if openai_voice_kind(_provider(settings, provider_id), payload.model_id):
            values["capabilities"] = {ModelCapability.REALTIME_AUDIO}
    await _apply_settings(
        ProviderSettingsService.create_manual_model(
            db,
            settings,
            owner_id,
            provider_id,
            values,
            payload.enabled,
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.put("/models/{model_id}")
async def update_model(
    model_id: UUID,
    payload: ModelRequest | AdaptiveModelRequest | InternalRealtimeModelRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    if isinstance(payload, InternalRealtimeModelRequest):
        current = _model(settings, model_id)
        provider = _provider(settings, current.provider_id)
        await _apply_settings(ProviderSettingsService.save_internal_realtime_model(
            db, settings, owner_id, provider_config=provider, name=payload.name,
            config=payload.bindings(), current=current, enabled=payload.enabled,
        ))
        return await _settings_response(db, settings, owner_id)
    await _apply_settings(
        ProviderSettingsService.update_model(
            db,
            settings,
            owner_id,
            model_id,
            payload.settings_values(update=True),
            payload.enabled,
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.patch("/models/{model_id}/enabled")
async def set_model_enabled(
    model_id: UUID,
    payload: EnabledRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.set_model_enabled(
            db, settings, owner_id, model_id, payload.enabled
        )
    )
    return await _settings_response(db, settings, owner_id)


@router.delete("/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model(
    model_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> None:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.delete_model(
            db, settings, owner_id, model_id
        )
    )


@router.post("/models/{model_id}/test")
async def test_model(
    model_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict[str, str]:
    settings, _owner_id = await _load_scoped_ai(db, scope, user)
    model = _model(settings, model_id)
    provider = _provider(settings, model.provider_id)
    if provider.adapter_type == "adaptive" or ModelCapability.CHAT not in model.capabilities:
        raise ApiError(409, "provider.modelCapabilityUnavailable")
    if (
        not provider.enabled
        or model.availability == ModelAvailability.MISSING
    ):
        raise ApiError(409, "provider.modelUnavailable")
    try:
        await ProviderService.complete(
            db,
            provider=provider,
            model=model,
            usage_context=UsageContext(user.id, "model_test") if user is not None else None,
            messages=[{"role": "user", "content": "Reply with OK only."}],
            tools=[],
            max_output_tokens=1_024,
        )
    except ProviderError as exc:
        logger.warning("Model connection test failed: %s", exc.public_code)
        raise ApiError(502, exc.public_code) from exc
    except Exception as exc:
        logger.exception("Unexpected model connection test failure")
        raise ApiError(502, "provider.requestFailed") from exc
    return {"status": "ok"}


@router.delete("/configuration/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> None:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(
        ProviderSettingsService.delete_provider(
            db,
            settings,
            owner_id,
            provider_id,
            delete_credential=delete_credential,
        )
    )


@router.post("/codex/login")
async def start_codex_login(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
    payload: CodexLoginRequest | None = None,
) -> dict[str, Any]:
    settings, owner_id = await _load_scoped_ai(db, scope, user, mutation=True)
    request = payload or CodexLoginRequest()
    new_provider = None
    if request.provider_id is not None:
        try:
            ProviderSettingsService.codex_provider(settings, request.provider_id)
        except ProviderSettingsError as exc:
            raise _provider_settings_api_error(exc) from exc
    else:
        new_provider = LlmProviderConfig(
            name=request.name, adapter_type="openai-codex", owner_id=owner_id,
            trust_level=request.trust_level, pseudonymization_enabled=request.pseudonymization_enabled,
            memory_policy=request.memory_policy, websocket_enabled=request.websocket_enabled,
        )
    try:
        attempt = await oauth_manager.start_login(
            owner_id, initiator_id=user.id if user else None,
            provider_id=request.provider_id, new_provider=new_provider,
        )
    except CodexOAuthError as exc:
        logger.warning("Codex device-code login could not be started: %s", exc.code)
        raise ApiError(502, exc.code) from exc
    return {
        "loginId": attempt.id,
        "verificationUrl": attempt.verification_url,
        "userCode": attempt.user_code,
        "intervalSeconds": attempt.interval,
        "expiresInSeconds": 15 * 60,
    }


@router.get("/codex/login/{login_id}")
async def codex_login_status(
    login_id: str,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> dict:
    _settings, owner_id = await _load_scoped_ai(db, scope, user, mutation=True)
    attempt, should_poll = oauth_manager.begin_poll(login_id, owner_id, user.id if user else None)
    if attempt is None:
        raise ApiError(404, "oauth.loginNotFound")
    if oauth_manager.expired(attempt):
        oauth_manager.finish(login_id)
        return {
            "status": "failed",
            "error": describe_error("oauth.loginExpired").payload(),
        }
    if not should_poll:
        return {"status": "pending"}
    try:
        device_token = await poll_device_code(attempt)
        if device_token is None:
            oauth_manager.end_poll(login_id)
            return {"status": "pending"}
        token = await exchange_code(device_token.authorization_code, device_token.code_verifier)
    except CodexOAuthError as exc:
        logger.warning("Codex device-code login failed: %s", exc.code)
        oauth_manager.finish(login_id)
        return {"status": "failed", "error": describe_error(exc.code).payload()}
    except Exception:
        logger.exception("Codex device-code login failed unexpectedly")
        oauth_manager.finish(login_id)
        return {
            "status": "failed",
            "error": describe_error("oauth.exchangeFailed").payload(),
        }
    try:
        settings, current_owner_id = await _load_scoped_ai(db, scope, user, for_update=True, mutation=True)
        if current_owner_id != owner_id:
            raise ApiError(404, "oauth.loginNotFound")
        provider = await ProviderSettingsService.connect_codex(
            db, settings, token, owner_id,
            provider_id=attempt.provider_id, new_provider=attempt.new_provider,
            store_credential=store_credential,
        )
    except ProviderSettingsError as exc:
        oauth_manager.finish(login_id)
        return {"status": "failed", "error": describe_error(exc.code).payload()}
    except Exception:
        logger.exception("Codex credential persistence failed")
        oauth_manager.finish(login_id)
        return {
            "status": "failed",
            "error": describe_error("oauth.exchangeFailed").payload(),
        }
    oauth_manager.finish(login_id)
    publish_quota_change(owner_id, provider.id, connection_changed=True)
    return {
        "status": "authenticated",
        "accountId": token.get("account_id"),
        "providerId": str(provider.id),
    }


@router.get("/{provider_id}/quota")
async def provider_quota(
    provider_id: UUID,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    user: Annotated[UserAccount, Depends(require_user)],
    refresh: bool = False,
) -> ProviderQuota | None:
    response.headers["Cache-Control"] = "private, no-store"
    settings = await load_effective_ai(db, user.id)
    provider = next((item for item in settings.providers if item.id == provider_id), None)
    if provider is None or (fetch := quota_fetcher(provider)) is None:
        return None
    connection = await visible_quota_connection(db, provider, user)
    if connection is None:
        return None
    user_id = user.id
    await db.rollback()
    quota = await load_quota(connection, fetch, force=refresh)
    # A reconnect or settings change may have completed while the upstream request was in flight.
    current = await load_credential(db, connection.credential_id, owner_id=connection.owner_id)
    if current is None or QuotaConnection.from_credential(provider.id, current) != connection:
        return None
    current_settings = await load_effective_ai(db, user_id)
    if not any(item.id == provider.id and item.enabled and item.credential_id == connection.credential_id
               and item.adapter_type == provider.adapter_type and item.owner_id == connection.owner_id
               and quota_fetcher(item) is fetch
               for item in current_settings.providers):
        return None
    return quota


@router.delete("/codex/{provider_id}/logout", status_code=status.HTTP_204_NO_CONTENT)
async def codex_logout(
    provider_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "instance",
    user: Annotated[UserAccount | None, Depends(require_user)] = None,
) -> None:
    settings, owner_id = await _load_scoped_ai(
        db, scope, user, for_update=True, mutation=True
    )
    await _apply_settings(ProviderSettingsService.disconnect_codex(db, settings, owner_id, provider_id))
    publish_quota_change(owner_id, provider_id, connection_changed=True)

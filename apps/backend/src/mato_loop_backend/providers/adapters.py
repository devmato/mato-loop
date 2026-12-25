from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.providers import anthropic, azure_speech
from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderRequest,
    ProviderResult,
    ReasoningDeltaCallback,
)
from mato_loop_backend.providers.codex import adapter as codex_adapter
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.codex.quota import fetch_quota as fetch_codex_quota
from mato_loop_backend.providers.github_copilot import adapter as copilot_adapter
from mato_loop_backend.providers.minimax.models import is_minimax
from mato_loop_backend.providers.minimax.quota import fetch_minimax_quota
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.providers.quota import QuotaFetcher
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig, ModelInputModality

ApiType = Literal["chat_completions", "responses", "messages"]
ProviderOperation = Callable[[], Awaitable[ProviderResult]]

@dataclass(frozen=True, slots=True)
class AdapterRuntime:
    read_credential: Callable[[Any], dict[str, Any]]
    refresh_codex_credential: Callable[..., Awaitable[dict[str, Any]]]
    codex_headers: Callable[..., dict[str, str]]
    discover_openai: Callable[..., Awaitable[list[DiscoveredModel]]]
    discover_codex: Callable[..., Awaitable[list[DiscoveredModel]]]
    discover_lemonade: Callable[..., Awaitable[list[DiscoveredModel]]]
    chat_completions: Callable[..., Awaitable[ProviderResult]]
    responses_api: Callable[..., Awaitable[ProviderResult]]


Discovery = Callable[
    [AdapterRuntime, AsyncSession, LlmProviderConfig, Any | None, float],
    Awaitable[list[DiscoveredModel]],
]
OperationFactory = Callable[
    [
        AdapterRuntime,
        AsyncSession,
        LlmProviderConfig,
        Any | None,
        str | None,
        ApiType,
        ProviderRequest,
        DeltaCallback | None,
        ReasoningDeltaCallback | None,
    ],
    Awaitable[ProviderOperation],
]


@dataclass(frozen=True, slots=True)
class ProviderAdapter:
    adapter_type: str
    discover: Discovery
    operation: OperationFactory
    forced_api_type: ApiType | None = None
    codex_auth: bool = False
    model_prefix: str = ""
    omit_generation_options: bool = False
    force_reasoning_summary: bool = False
    supports_prompt_cache: bool = False
    include_stream_usage: bool = False
    reasoning_profile_for_responses: bool = False
    controls_thinking_without_profile: bool = False
    fetch_quota: QuotaFetcher | None = None

    def api_type(self, provider: LlmProviderConfig, model: ModelConfig) -> ApiType:
        if self.adapter_type == "github-copilot":
            discovered = model.discovery_metadata.get("copilot_api_type")
            if discovered not in ("chat_completions", "responses"):
                raise ProviderError("Synchronize GitHub Copilot models first", code="provider.configurationInvalid")
            return cast(ApiType, discovered)
        if self.forced_api_type is not None:
            return self.forced_api_type
        return cast(
            ApiType, str(provider.config.get("api_type") or "chat_completions")
        )

    def endpoint(self, provider: LlmProviderConfig) -> str:
        if self.codex_auth:
            return codex_oauth.CODEX_RESPONSES_URL
        if self.adapter_type == "anthropic":
            return anthropic.BASE_URL
        return str(provider.config.get("base_url") or "").rstrip("/")


def supports_native_media(
    provider: LlmProviderConfig, model: ModelConfig, modality: str,
) -> bool:
    if modality not in model.input_modalities:
        return False
    if provider.adapter_type == "openai-compatible" and provider.config.get("api_type") == "messages":
        return modality == ModelInputModality.IMAGE or modality == (
            ModelInputModality.VIDEO if is_minimax(provider) else ModelInputModality.PDF
        )
    if modality == ModelInputModality.IMAGE:
        return provider.adapter_type in {
            "openai-compatible", "openai-codex", "github-copilot", "lemonade", "anthropic",
        }
    if modality == ModelInputModality.PDF:
        return provider.adapter_type in {"anthropic", "openai-compatible"}
    if modality == ModelInputModality.OFFICE:
        return provider.adapter_type == "openai-compatible" and provider.config.get("api_type") == "responses"
    if provider.adapter_type == "openai-codex":
        return modality == ModelInputModality.AUDIO
    return (
        modality in {ModelInputModality.AUDIO, ModelInputModality.VIDEO}
        and provider.adapter_type == "openai-compatible"
        and (provider.config.get("api_type") or "chat_completions") == "chat_completions"
    )


def native_modalities(provider: LlmProviderConfig, model: ModelConfig) -> frozenset[str]:
    return frozenset(kind for kind in model.input_modalities if supports_native_media(provider, model, kind))


def _base_url(provider: LlmProviderConfig) -> str:
    base_url = str(provider.config.get("base_url") or "").rstrip("/")
    if not base_url:
        raise ProviderError(
            "Provider base URL is missing", code="provider.configurationInvalid"
        )
    return base_url


async def _discover_openai(
    runtime: AdapterRuntime,
    _db: AsyncSession,
    provider: LlmProviderConfig,
    credential: Any | None,
    timeout: float,
) -> list[DiscoveredModel]:
    payload = runtime.read_credential(credential) if credential else {}
    if provider.config.get("api_type") == "messages":
        return await anthropic.discover_messages(
            _base_url(provider), anthropic.compatible_headers(provider, payload.get("api_key")), timeout,
        )
    return await runtime.discover_openai(
        base_url=_base_url(provider),
        api_key=payload.get("api_key"),
        timeout=timeout,
    )


async def _discover_lemonade(
    runtime: AdapterRuntime,
    _db: AsyncSession,
    provider: LlmProviderConfig,
    credential: Any | None,
    timeout: float,
) -> list[DiscoveredModel]:
    payload = runtime.read_credential(credential) if credential else {}
    return await runtime.discover_lemonade(
        base_url=_base_url(provider),
        api_key=payload.get("api_key"),
        timeout=timeout,
    )


async def _discover_azure_speech(
    runtime: AdapterRuntime,
    _db: AsyncSession,
    provider: LlmProviderConfig,
    credential: Any | None,
    timeout: float,
) -> list[DiscoveredModel]:
    payload = runtime.read_credential(credential) if credential else {}
    return await azure_speech.discover_models(
        base_url=_base_url(provider),
        api_key=payload.get("api_key"),
        timeout=timeout,
    )


async def _media_only_operation(
    _runtime: AdapterRuntime,
    _db: AsyncSession,
    _provider: LlmProviderConfig,
    _credential: Any | None,
    _api_key: str | None,
    _api_type: ApiType,
    _request: ProviderRequest,
    _on_delta: DeltaCallback | None,
    _on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderOperation:
    raise ProviderError(
        "Provider supports media operations only", code="provider.modelCapabilityUnavailable"
    )


async def _openai_operation(
    runtime: AdapterRuntime,
    _db: AsyncSession,
    provider: LlmProviderConfig,
    _credential: Any | None,
    api_key: str | None,
    api_type: ApiType,
    request: ProviderRequest,
    on_delta: DeltaCallback | None,
    on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderOperation:
    base_url = _base_url(provider)
    if api_type == "messages":
        return anthropic.messages_operation(
            base_url, anthropic.compatible_headers(provider, api_key), request, on_delta, on_reasoning,
        )
    if api_type == "responses":
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        async def execute() -> ProviderResult:
            return await runtime.responses_api(
                url=f"{base_url}/responses",
                headers=headers,
                request=request,
                on_delta=on_delta,
                on_reasoning=on_reasoning,
            )

        return execute

    async def execute() -> ProviderResult:
        return await runtime.chat_completions(
            base_url=base_url,
            api_key=api_key,
            request=request,
            on_delta=on_delta,
            on_reasoning=on_reasoning,
        )

    return execute


_OPENAI_COMPATIBLE = ProviderAdapter(
    adapter_type="openai-compatible",
    discover=_discover_openai,
    operation=_openai_operation,
    include_stream_usage=True,
)
_CODEX = ProviderAdapter(
    adapter_type="openai-codex",
    discover=codex_adapter.discover,
    operation=codex_adapter.operation,
    fetch_quota=fetch_codex_quota,
    forced_api_type="responses",
    codex_auth=True,
    model_prefix="openai-codex/",
    omit_generation_options=True,
    force_reasoning_summary=True,
    supports_prompt_cache=True,
    reasoning_profile_for_responses=True,
)
_GITHUB_COPILOT = ProviderAdapter(
    adapter_type="github-copilot",
    discover=copilot_adapter.discover,
    operation=copilot_adapter.operation,
    supports_prompt_cache=True,
)
_LEMONADE = ProviderAdapter(
    adapter_type="lemonade",
    discover=_discover_lemonade,
    operation=_openai_operation,
    forced_api_type="chat_completions",
    include_stream_usage=True,
    controls_thinking_without_profile=True,
)
_AZURE_SPEECH = ProviderAdapter(
    adapter_type="azure-speech",
    discover=_discover_azure_speech,
    operation=_media_only_operation,
)
_ANTHROPIC = ProviderAdapter(
    adapter_type="anthropic",
    discover=anthropic.discover,
    operation=anthropic.operation,
    forced_api_type="messages",
)

PROVIDER_ADAPTERS: Mapping[str, ProviderAdapter] = MappingProxyType(
    {
        adapter.adapter_type: adapter
        for adapter in (_OPENAI_COMPATIBLE, _CODEX, _GITHUB_COPILOT, _LEMONADE, _AZURE_SPEECH, _ANTHROPIC)
    }
)


def quota_fetcher(provider: LlmProviderConfig) -> QuotaFetcher | None:
    if is_minimax(provider):
        return fetch_minimax_quota
    adapter = PROVIDER_ADAPTERS.get(provider.adapter_type)
    return adapter.fetch_quota if adapter is not None else None

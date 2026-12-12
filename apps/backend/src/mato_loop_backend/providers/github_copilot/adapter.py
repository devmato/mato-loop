from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderRequest,
    ProviderResult,
    ReasoningDeltaCallback,
    ReportedUsage,
)
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.providers.responses_socket import HandshakeRejected, RetryOverHttp
from mato_loop_backend.settings.models import LlmProviderConfig

if TYPE_CHECKING:
    from mato_loop_backend.providers.adapters import AdapterRuntime, ApiType, ProviderOperation

from mato_loop_backend.providers.github_copilot import account


def _reported_usage(frame: Mapping[str, Any]) -> ReportedUsage | None:
    billing = frame.get("copilot_usage")
    nanos = billing.get("total_nano_aiu") if isinstance(billing, dict) else None
    if type(nanos) is int and 0 <= nanos <= 2**63 - 1:
        return ReportedUsage(nanos, "github_ai_credit")
    return None


def _copilot_token(api_key: str | None) -> str:
    if not api_key:
        raise ProviderError("GitHub Copilot is not connected", code="provider.notConnected")
    return api_key


async def discover(
    runtime: AdapterRuntime,
    _db: AsyncSession,
    _provider: LlmProviderConfig,
    credential: Any | None,
    timeout: float,
) -> list[DiscoveredModel]:
    payload = runtime.read_credential(credential) if credential else {}
    return await account.discover_models(_copilot_token(payload.get("api_key")), timeout)


async def operation(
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
    token = _copilot_token(api_key)
    headers = account.headers(token, request)
    base_url: str | None = None
    usage = request.usage_context
    websocket = bool(
        api_type == "responses" and request.copilot_websocket and request.stream
        and usage is not None and usage.purpose == "chat" and usage.session_id is not None
        and request.prompt_cache_key and provider.websocket_enabled
        and get_runtime_config().copilot_websocket_enabled
    )
    refreshed = False

    response_started = False

    def note_response(_headers: Mapping[str, str]) -> None:
        nonlocal response_started
        response_started = True

    async def complete() -> ProviderResult:
        assert base_url is not None
        callbacks = {"on_delta": on_delta, "on_reasoning": on_reasoning, "read_reported_usage": _reported_usage}
        if api_type == "responses":
            return await runtime.responses_api(
                url=f"{base_url}/responses", headers=headers, request=request, redact_errors=True,
                on_response_headers=note_response,
                **({"responses_websocket": True} if websocket else {}), **callbacks,
            )
        return await runtime.chat_completions(
            base_url=base_url, api_key=None, extra_headers=headers, request=request, redact_errors=True, **callbacks,
        )

    async def execute() -> ProviderResult:
        nonlocal base_url, websocket, refreshed, response_started
        if base_url is None:
            base_url = await account.account_api_url(token, request.timeout)
        while True:
            response_started = False
            try:
                return await complete()
            except RetryOverHttp as error:
                websocket = False
                if error.status_code == 404:
                    account.forget_api_url(token, base_url)
                    if not refreshed:
                        base_url = None
                        refreshed = True
                raise
            except ProviderError as error:
                if error.status_code not in {401, 404} or response_started or (
                    websocket and not isinstance(error, HandshakeRejected)
                ):
                    raise
                account.forget_api_url(token, base_url)
                if refreshed:
                    raise
                refreshed = True
                previous = base_url
                base_url = await account.account_api_url(token, request.timeout)
                if base_url == previous:
                    raise

    return execute

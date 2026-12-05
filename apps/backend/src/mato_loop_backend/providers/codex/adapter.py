from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderRequest,
    ProviderResult,
    ReasoningDeltaCallback,
)
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.settings.models import LlmProviderConfig

if TYPE_CHECKING:
    from mato_loop_backend.providers.adapters import AdapterRuntime, ApiType, ProviderOperation

from collections.abc import Mapping

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.codex.socket import RetryOverHttp


async def discover(
    runtime: AdapterRuntime,
    db: AsyncSession,
    provider: LlmProviderConfig,
    credential: Any | None,
    timeout: float,
) -> list[DiscoveredModel]:
    if credential is None:
        raise ProviderError(
            "ChatGPT Codex is not connected", code="provider.notConnected"
        )
    refreshed = await runtime.refresh_codex_credential(
        db, credential, owner_id=provider.owner_id
    )
    return await runtime.discover_codex(
        access_token=refreshed["access"],
        account_id=refreshed.get("account_id"),
        timeout=timeout,
    )


async def operation(
    runtime: AdapterRuntime,
    db: AsyncSession,
    provider: LlmProviderConfig,
    credential: Any | None,
    _api_key: str | None,
    _api_type: ApiType,
    request: ProviderRequest,
    on_delta: DeltaCallback | None,
    on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderOperation:
    if credential is None:
        raise ProviderError(
            "ChatGPT Codex is not connected", code="provider.notConnected"
        )
    refreshed = await runtime.refresh_codex_credential(
        db, credential, owner_id=provider.owner_id
    )
    headers = runtime.codex_headers(
        refreshed,
        accept="text/event-stream" if request.stream else "application/json",
    )
    headers["OpenAI-Beta"] = "responses=experimental"
    if request.prompt_cache_key:
        headers["session-id"] = request.prompt_cache_key
    state = request.turn_state
    binding = (*(request.continuation_scope[key] for key in sorted(request.continuation_scope)),
               request.prompt_cache_key, request.model, request.service_tier, refreshed.get("account_id"))
    if state is not None and state.binding != binding:
        state.binding, state.routing_token = binding, None

    def capture_headers(response_headers: Mapping[str, str]) -> None:
        token = response_headers.get("x-codex-turn-state")
        if state is not None and state.routing_token is None and token and len(token) <= 4096:
            state.routing_token = token

    websocket = bool(state is not None and request.prompt_cache_key and request.stream and get_runtime_config().codex_websocket_enabled)

    async def execute() -> ProviderResult:
        nonlocal websocket
        attempt_headers = dict(headers)
        if state is not None and state.routing_token:
            attempt_headers["x-codex-turn-state"] = state.routing_token
        try:
            return await runtime.responses_api(
                url=codex_oauth.CODEX_RESPONSES_URL, headers=attempt_headers, request=request,
                on_delta=on_delta, on_reasoning=on_reasoning, on_response_headers=capture_headers,
                **({"codex_websocket": True} if websocket else {}),
            )
        except RetryOverHttp:
            websocket = False
            raise

    return execute

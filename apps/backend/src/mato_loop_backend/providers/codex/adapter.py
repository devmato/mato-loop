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
)
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.codex.quota import (
    fetch_quota,
    quota_from_event,
    quota_from_headers,
    without_short_window,
)
from mato_loop_backend.providers.codex.socket import RetryOverHttp
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.providers.quota import (
    QuotaConnection,
    QuotaSnapshot,
    observe_quota,
    schedule_quota_refresh,
)
from mato_loop_backend.settings.models import LlmProviderConfig

if TYPE_CHECKING:
    from mato_loop_backend.providers.adapters import AdapterRuntime, ApiType, ProviderOperation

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
    replay_destination = request.continuation_scope.get("replayDestination")
    account_id = refreshed.get("account_id")
    if (replay_destination and replay_destination.get("account") != account_id) or any(
        (binding := message.get("_host_context_destination")) and binding.get("account") != account_id
        for message in request.messages
    ):
        raise ProviderError("Codex account changed while preparing context", code="provider.configurationInvalid")
    headers["OpenAI-Beta"] = "responses=experimental"
    if request.prompt_cache_key:
        headers["session-id"] = request.prompt_cache_key
    state = request.turn_state
    binding = (*(request.continuation_scope[key] for key in sorted(request.continuation_scope)),
               request.prompt_cache_key, request.model, request.service_tier, account_id)
    if state is not None and state.binding != binding:
        state.binding, state.routing_token = binding, None

    connection = (QuotaConnection.from_credential(provider.id, credential)
                  if getattr(credential, "kind", None) == "codex-oauth" else None)
    observed_quota = False
    plan = codex_oauth.decode_plan_type(refreshed["access"])

    async def capture_quota(quota: QuotaSnapshot | None) -> None:
        nonlocal observed_quota
        quota = without_short_window(quota, plan)
        if connection is not None and quota is not None:
            await observe_quota(connection, quota)
            observed_quota = True

    def capture_headers(response_headers: Mapping[str, str]) -> None:
        token = response_headers.get("x-codex-turn-state")
        if state is not None and state.routing_token is None and token and len(token) <= 4096:
            state.routing_token = token

    async def capture_quota_headers(response_headers: Mapping[str, str]) -> None:
        await capture_quota(quota_from_headers(response_headers))

    async def capture_rate_limits(event: Mapping[str, object]) -> None:
        await capture_quota(quota_from_event(event))

    websocket = bool(state is not None and request.prompt_cache_key and request.stream and get_runtime_config().codex_websocket_enabled)

    async def execute() -> ProviderResult:
        nonlocal websocket, observed_quota
        observed_quota = False
        attempt_headers = dict(headers)
        if state is not None and state.routing_token:
            attempt_headers["x-codex-turn-state"] = state.routing_token
        try:
            result = await runtime.responses_api(
                url=codex_oauth.CODEX_RESPONSES_URL, headers=attempt_headers, request=request,
                on_delta=on_delta, on_reasoning=on_reasoning, on_response_headers=capture_headers,
                on_codex_quota_headers=capture_quota_headers,
                on_codex_rate_limits=capture_rate_limits,
                **({"codex_websocket": True} if websocket else {}),
            )
        except RetryOverHttp:
            websocket = False
            raise
        except ProviderError as error:
            if error.status_code == 429 and connection is not None and not observed_quota:
                schedule_quota_refresh(connection, fetch_quota)
            raise
        if connection is not None and not observed_quota:
            schedule_quota_refresh(connection, fetch_quota)
        return result

    return execute

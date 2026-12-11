from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderRequest,
    ProviderResult,
    ReasoningDeltaCallback,
    ReportedUsage,
)
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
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
    _provider: LlmProviderConfig,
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

    async def execute() -> ProviderResult:
        nonlocal base_url
        if base_url is None:
            base_url = await account.account_api_url(token, request.timeout)
        callbacks = {"on_delta": on_delta, "on_reasoning": on_reasoning, "read_reported_usage": _reported_usage}
        if api_type == "responses":
            return await runtime.responses_api(
                url=f"{base_url}/responses", headers=headers, request=request, redact_errors=True, **callbacks,
            )
        return await runtime.chat_completions(
            base_url=base_url, api_key=None, extra_headers=headers, request=request, redact_errors=True, **callbacks,
        )

    return execute

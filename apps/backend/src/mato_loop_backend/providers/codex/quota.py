from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime

import httpx

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.providers.codex import oauth
from mato_loop_backend.providers.codex.auth import codex_headers, refresh_codex_credential
from mato_loop_backend.providers.quota import QuotaConnection, QuotaSnapshot, QuotaWindow
from mato_loop_backend.security import load_credential

_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_TIMEOUT = 5


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= 253402300799 else None


def _window(used: object, seconds: object, reset: object) -> QuotaWindow | None:
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    return QuotaWindow(
        remaining_percent=round(100 - used),
        window_seconds=_positive_int(seconds),
        reset_at=_positive_int(reset),
    )


def _snapshot(*candidates: QuotaWindow | None) -> QuotaSnapshot | None:
    windows = [window for window in candidates if window is not None]
    return QuotaSnapshot(windows=windows, observed_at=datetime.now(UTC)) if windows else None


def without_short_window(quota: QuotaSnapshot | None, plan: object) -> QuotaSnapshot | None:
    if quota is None or not isinstance(plan, str) or plan.strip().lower() != "pro":
        return quota
    windows = [window for window in quota.windows if window.window_seconds != 5 * 3600]
    return quota.model_copy(update={"windows": windows}) if windows else None


def _parse_quota(payload: object, fallback_plan: str | None) -> QuotaSnapshot | None:
    limits = payload.get("rate_limit") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return None
    snapshot = _snapshot(*(
        _window(window.get("used_percent"), window.get("limit_window_seconds"), window.get("reset_at"))
        for name in ("primary_window", "secondary_window") if isinstance(window := limits.get(name), dict)
    ))
    return without_short_window(snapshot, payload.get("plan_type") or fallback_plan)


def quota_from_event(event: Mapping[str, object]) -> QuotaSnapshot | None:
    limit = event.get("metered_limit_name") or event.get("limit_name") or "codex"
    limits = event.get("rate_limits")
    if not isinstance(limit, str) or limit.strip().lower() != "codex" or not isinstance(limits, dict):
        return None
    snapshot = _snapshot(*(
        _window(window.get("used_percent"), minutes * 60 if (minutes := _positive_int(
            window.get("window_minutes"))) else None, window.get("reset_at"))
        for name in ("primary", "secondary") if isinstance(window := limits.get(name), dict)
    ))
    return without_short_window(snapshot, event.get("plan_type"))


def quota_from_headers(headers: Mapping[str, str]) -> QuotaSnapshot | None:
    windows = []
    for name in ("primary", "secondary"):
        prefix = f"x-codex-{name}-"
        if (percent := headers.get(prefix + "used-percent")) is None:
            continue
        try:
            used = float(percent)
            minutes = int(headers.get(prefix + "window-minutes", "0"))
            reset = int(headers.get(prefix + "reset-at", "0"))
        except ValueError:
            continue
        # Codex may send an empty header window as all zeroes.
        if used or minutes > 0 or reset > 0:
            windows.append(_window(used, minutes * 60, reset))
    return _snapshot(*windows)


async def fetch_quota(connection: QuotaConnection) -> QuotaSnapshot | None:
    async with AsyncSessionFactory() as db:
        credential = await load_credential(db, connection.credential_id, owner_id=connection.owner_id)
        if (credential is None or credential.kind != "codex-oauth"
                or QuotaConnection.from_credential(connection.provider_id, credential) != connection):
            return None
        payload = await refresh_codex_credential(db, credential, owner_id=connection.owner_id)
        if QuotaConnection.from_credential(connection.provider_id, credential) != connection:
            return None
        headers = codex_headers(payload)
    observed_at = datetime.now(UTC)
    async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as client:
        response = await client.get(_USAGE_URL, headers=headers)
        response.raise_for_status()
        quota = _parse_quota(response.json(), oauth.decode_plan_type(payload["access"]))
    # Use the request start so a slow lookup cannot overwrite a live observation received in the meantime.
    return quota.model_copy(update={"observed_at": observed_at}) if quota is not None else None

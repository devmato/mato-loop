from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic
from uuid import UUID

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.change_events import change_events
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import Credential
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex.auth import codex_headers, refresh_codex_credential
from mato_loop_backend.security import load_credential, read_credential

logger = logging.getLogger(__name__)
_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_TIMEOUT = 5
_SUCCESS_TTL = 30
_FAILURE_TTL = 10
_CACHE_LIMIT = 128


class CodexQuotaWindow(BaseModel):
    remaining_percent: int = Field(serialization_alias="remainingPercent")
    window_seconds: int | None = Field(serialization_alias="windowSeconds")
    reset_at: int | None = Field(serialization_alias="resetAt")


class CodexQuota(BaseModel):
    windows: list[CodexQuotaWindow]
    observed_at: datetime = Field(serialization_alias="observedAt")


type _QuotaKey = tuple[UUID | None, UUID, bytes]
_cache: OrderedDict[_QuotaKey, tuple[float, CodexQuota | None]] = OrderedDict()
_in_flight: dict[_QuotaKey, asyncio.Task[CodexQuota | None]] = {}
_deferred: dict[_QuotaKey, asyncio.TimerHandle] = {}


def quota_key(credential: Credential) -> _QuotaKey:
    # A reconnect can replace the account in place. The encrypted payload changes on every write.
    return credential.user_id, credential.id, sha256(credential.encrypted_payload).digest()


def publish_quota_change(owner_id: UUID | None, provider_id: UUID, *, connection_changed: bool = False) -> None:
    resource = "codex_quota_connection" if connection_changed else "codex_quota"
    if owner_id is None:
        resource = f"shared_{resource}"
    change_events.publish(owner_id, {(resource, provider_id)}, admin_only=owner_id is None)


def cache_quota(key: _QuotaKey, provider_id: UUID, quota: CodexQuota | None) -> None:
    if (pending := _deferred.pop(key, None)) is not None:
        pending.cancel()
    previous = _cache.get(key, (0, None))[1]
    ttl = _SUCCESS_TTL if quota is not None else _FAILURE_TTL
    if quota is not None:
        now = datetime.now(UTC).timestamp()
        ttl = min([ttl, *(w.reset_at - now for w in quota.windows if w.reset_at and w.reset_at > now)])
    _cache[key] = (monotonic() + ttl, quota)
    _cache.move_to_end(key)
    if len(_cache) > _CACHE_LIMIT:
        _cache.popitem(last=False)
    if (previous.windows if previous else []) != (quota.windows if quota else []):
        publish_quota_change(key[0], provider_id)


def _positive_int(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= 253402300799 else None


def _window(used: object, seconds: object, reset: object) -> CodexQuotaWindow | None:
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    return CodexQuotaWindow(
        remaining_percent=round(100 - used),
        window_seconds=_positive_int(seconds),
        reset_at=_positive_int(reset),
    )


def _snapshot(*candidates: CodexQuotaWindow | None) -> CodexQuota | None:
    windows = [window for window in candidates if window is not None]
    return CodexQuota(windows=windows, observed_at=datetime.now(UTC)) if windows else None


def _parse_quota(payload: object) -> CodexQuota | None:
    limits = payload.get("rate_limit") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return None
    return _snapshot(*(
        _window(window.get("used_percent"), window.get("limit_window_seconds"), window.get("reset_at"))
        for name in ("primary_window", "secondary_window") if isinstance(window := limits.get(name), dict)
    ))


def quota_from_event(event: Mapping[str, object]) -> CodexQuota | None:
    limit = event.get("metered_limit_name") or event.get("limit_name") or "codex"
    limits = event.get("rate_limits")
    if not isinstance(limit, str) or limit.strip().lower() != "codex" or not isinstance(limits, dict):
        return None
    return _snapshot(*(
        _window(window.get("used_percent"), minutes * 60 if (minutes := _positive_int(
            window.get("window_minutes"))) else None, window.get("reset_at"))
        for name in ("primary", "secondary") if isinstance(window := limits.get(name), dict)
    ))


def quota_from_headers(headers: Mapping[str, str]) -> CodexQuota | None:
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


async def _fetch_quota(key: _QuotaKey, provider_id: UUID, headers: dict[str, str] | None) -> CodexQuota | None:
    previous = _cache.get(key)
    quota = None
    try:
        if headers is None:
            # Background refreshes must not reuse authorization from a replaced connection.
            async with AsyncSessionFactory() as db:
                credential = await load_credential(db, key[1], owner_id=key[0])
                if credential is None or credential.kind != "codex-oauth" or quota_key(credential) != key:
                    return None
                headers = codex_headers(read_credential(credential))
        async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(
            timeout=_TIMEOUT, follow_redirects=False
        ) as client:
            response = await client.get(_USAGE_URL, headers=headers)
            response.raise_for_status()
            quota = _parse_quota(response.json())
    except Exception:
        logger.debug("Codex quota lookup failed")
    finally:
        _in_flight.pop(key, None)
    # A model response may have supplied a newer observation during this lookup.
    if (latest := _cache.get(key)) is not None and latest is not previous:
        return latest[1]
    cache_quota(key, provider_id, quota)
    return quota


def _start_refresh(
    key: _QuotaKey, provider_id: UUID, headers: dict[str, str] | None
) -> asyncio.Task[CodexQuota | None] | None:
    if (pending := _deferred.pop(key, None)) is not None:
        pending.cancel()
    task = _in_flight.get(key)
    if task is None and len(_in_flight) < _CACHE_LIMIT:
        task = _in_flight[key] = asyncio.create_task(_fetch_quota(key, provider_id, headers))
    return task


def schedule_quota_refresh(key: _QuotaKey, provider_id: UUID) -> None:
    if key in _deferred:
        return
    cached = _cache.get(key)
    delay = cached[0] - monotonic() if cached else 0
    if delay <= 0:
        _start_refresh(key, provider_id, None)
    elif len(_deferred) < _CACHE_LIMIT:
        def refresh() -> None:
            _deferred.pop(key, None)
            current = _cache.get(key)
            if current is cached or current is None or current[0] <= monotonic():
                _start_refresh(key, provider_id, None)

        _deferred[key] = asyncio.get_running_loop().call_later(delay, refresh)


async def load_codex_quota(
    db: AsyncSession, credential_id: UUID, *, owner_id: UUID | None, provider_id: UUID
) -> CodexQuota | None:
    credential = await load_credential(db, credential_id, owner_id=owner_id, populate_existing=True)
    if credential is None or credential.kind != "codex-oauth":
        return None
    key = quota_key(credential)
    if (cached := _cache.get(key)) is not None and cached[0] > monotonic():
        return cached[1]
    if (task := _in_flight.get(key)) is not None:
        await db.rollback()
        return await asyncio.shield(task)
    try:
        payload = await refresh_codex_credential(db, credential, owner_id=owner_id)
        if credential.kind != "codex-oauth":
            return None
        key = quota_key(credential)
        headers = codex_headers(payload)
    except (ProviderError, OSError, KeyError, TypeError, ValueError):
        logger.debug("Codex quota credentials unavailable")
        if (cached := _cache.get(key)) is not None and cached[0] > monotonic():
            return cached[1]
        cache_quota(key, provider_id, None)
        return None

    # Release the read transaction before any wait on the quota service.
    await db.rollback()
    if (cached := _cache.get(key)) is not None and cached[0] > monotonic():
        return cached[1]
    task = _start_refresh(key, provider_id, headers)
    return await asyncio.shield(task) if task else None

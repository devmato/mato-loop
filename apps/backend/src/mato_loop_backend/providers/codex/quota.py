from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from datetime import UTC, datetime
from hashlib import sha256
from time import monotonic
from uuid import UUID

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import Credential
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex.auth import codex_headers, refresh_codex_credential
from mato_loop_backend.security import load_credential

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


def _key(credential: Credential) -> _QuotaKey:
    # A reconnect can replace the account in place. The encrypted payload changes on every write.
    return credential.user_id, credential.id, sha256(credential.encrypted_payload).digest()


def _cache_result(key: _QuotaKey, quota: CodexQuota | None) -> None:
    ttl = _SUCCESS_TTL if quota is not None else _FAILURE_TTL
    _cache[key] = (monotonic() + ttl, quota)
    _cache.move_to_end(key)
    if len(_cache) > _CACHE_LIMIT:
        _cache.popitem(last=False)


def _parse_quota(payload: object) -> CodexQuota | None:
    limits = payload.get("rate_limit") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return None
    windows = []
    for name in ("primary_window", "secondary_window"):
        window = limits.get(name)
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        if type(used) is not int or not 0 <= used <= 100:
            continue
        seconds = window.get("limit_window_seconds")
        reset = window.get("reset_at")
        windows.append(
            CodexQuotaWindow(
                remaining_percent=100 - used,
                window_seconds=seconds if type(seconds) is int and seconds > 0 else None,
                reset_at=reset if type(reset) is int and reset > 0 else None,
            )
        )
    return CodexQuota(windows=windows, observed_at=datetime.now(UTC)) if windows else None


async def _fetch_quota(key: _QuotaKey, headers: dict[str, str]) -> CodexQuota | None:
    quota = None
    try:
        async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(
            timeout=_TIMEOUT, follow_redirects=False
        ) as client:
            response = await client.get(_USAGE_URL, headers=headers)
            response.raise_for_status()
            quota = _parse_quota(response.json())
    except (TimeoutError, httpx.HTTPError, TypeError, ValueError, RecursionError):
        logger.debug("Codex quota lookup failed")
    finally:
        _in_flight.pop(key, None)
    _cache_result(key, quota)
    return quota


async def load_codex_quota(
    db: AsyncSession, credential_id: UUID, *, owner_id: UUID | None
) -> CodexQuota | None:
    credential = await load_credential(db, credential_id, owner_id=owner_id, populate_existing=True)
    if credential is None or credential.kind != "codex-oauth":
        return None
    key = _key(credential)
    if (cached := _cache.get(key)) is not None and cached[0] > monotonic():
        return cached[1]
    if (task := _in_flight.get(key)) is not None:
        await db.rollback()
        return await asyncio.shield(task)
    try:
        payload = await refresh_codex_credential(db, credential, owner_id=owner_id)
        if credential.kind != "codex-oauth":
            return None
        key = _key(credential)
        headers = codex_headers(payload)
    except (ProviderError, OSError, KeyError, TypeError, ValueError):
        logger.debug("Codex quota credentials unavailable")
        _cache_result(key, None)
        return None

    # Release the read transaction before any wait on the quota service.
    await db.rollback()
    if (cached := _cache.get(key)) is not None and cached[0] > monotonic():
        return cached[1]
    if (task := _in_flight.get(key)) is None:
        if len(_in_flight) >= _CACHE_LIMIT:
            return None
        task = _in_flight[key] = asyncio.create_task(_fetch_quota(key, headers))
    return await asyncio.shield(task)

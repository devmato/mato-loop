"""Optional chat-template-aware counting on OpenAI-compatible inference servers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx

from mato_loop_backend.providers.base import ProviderRequest
from mato_loop_backend.providers.openai_compatible import _chat_body
from mato_loop_backend.settings.models import LlmProviderConfig

_unavailable_until: dict[tuple[UUID, str, UUID | None, str], float] = {}
logger = logging.getLogger(__name__)
UsageHistory = tuple[tuple, list[tuple[str, str]]]


def chat_token_count_payload(request: ProviderRequest) -> dict[str, Any]:
    body = _chat_body(request)
    return {name: body[name] for name in ("model", "messages", "tools", "chat_template_kwargs") if name in body}


@dataclass(frozen=True, slots=True)
class ChatUsageSample:
    """Budget signal for append-only source history, never replay authority."""

    message_count: int
    fingerprint: bytes
    estimate: int
    actual: int

    def snapshot(self) -> dict:
        return {'v': 3, 'count': self.message_count, 'digest': self.fingerprint.hex(), 'estimate': self.estimate, 'actual': self.actual}

    @classmethod
    def restore(cls, saved: Any) -> ChatUsageSample | None:
        if not isinstance(saved, dict) or saved.get('v') != 3 or not all(
            type(saved.get(k)) is int and saved[k] > 0 for k in ('count', 'estimate', 'actual')
        ):
            return None
        digest = saved.get('digest')
        if not isinstance(digest, str) or len(digest) != 64:
            return None
        try:
            return cls(saved['count'], bytes.fromhex(digest), saved['estimate'], saved['actual'])
        except ValueError:
            return None

    @staticmethod
    def _fingerprint(history: UsageHistory, count: int) -> bytes:
        binding, sources = history
        return hashlib.sha256(json.dumps([binding, sources[:count]], sort_keys=True).encode()).digest()

    @classmethod
    def record(cls, history: UsageHistory | None, estimate: int, actual: int | None) -> ChatUsageSample | None:
        if history is None or not history[1] or type(actual) is not int or actual <= 0 or estimate <= 0:
            return None
        count = len(history[1])
        return cls(count, cls._fingerprint(history, count), estimate, actual)

    def calibrated_tokens(self, history: UsageHistory, estimate: int) -> int | None:
        if len(history[1]) < self.message_count or self._fingerprint(history, self.message_count) != self.fingerprint:
            return None
        growth = max(0, estimate - self.estimate)
        scaled_growth = (growth * min(2 * self.estimate, max(self.estimate, self.actual)) + self.estimate - 1) // self.estimate
        return self.actual + scaled_growth


async def count_chat_tokens(
    provider: LlmProviderConfig, request: ProviderRequest, *, api_key: str | None,
) -> int | None:
    base_url = str(provider.config.get("base_url") or "").rstrip("/")
    if (provider.adapter_type != "openai-compatible" or provider.config.get("api_type", "chat_completions") != "chat_completions"
            or not base_url or request.media):
        return None
    key = (provider.id, base_url, provider.credential_id, request.model)
    if _unavailable_until.get(key, 0) > time.monotonic():
        return None
    payload = await asyncio.to_thread(chat_token_count_payload, request)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    retry_after = 60
    try:
        async with asyncio.timeout(min(request.timeout, 3)), httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
            response = await client.post(
                f"{base_url.removesuffix('/v1')}/tokenize", json=payload, headers=headers,
            )
        if response.status_code in {404, 405, 501}:
            retry_after = 3_600
        response.raise_for_status()
        data = response.json()
        count = data.get("count") if isinstance(data, dict) else None
        if type(count) is int and count > 0:
            _unavailable_until.pop(key, None)
            return count
        logger.info("Provider token count unavailable: invalid count (status=%s)", response.status_code)
    except httpx.HTTPStatusError as exc:
        logger.info("Provider token count unavailable: status=%s", exc.response.status_code)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        logger.info("Provider token count unavailable: %s", type(exc).__name__)
    if len(_unavailable_until) >= 256:
        _unavailable_until.pop(next(iter(_unavailable_until)))
    _unavailable_until[key] = time.monotonic() + retry_after
    return None

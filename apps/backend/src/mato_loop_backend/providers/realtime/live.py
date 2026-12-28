"""OpenAI Live primary WebSocket. The caller owns transcript and delegation state."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Self

import aiohttp
from pydantic import BaseModel, Field, ValidationError

from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.realtime.transport import MAX_MESSAGE_BYTES, RealtimeEndpoint

logger = logging.getLogger(__name__)

_ENDPOINT = RealtimeEndpoint("https://api.openai.com/v1", "openai-realtime")
_PCM = {"type": "audio/pcm", "rate": 24000}
_WRITE_TIMEOUT = 5
_FINALIZE_TIMEOUT = 5


class _Config(BaseModel, strict=True):
    model: str = Field(pattern=r"^gpt-live(?:-[A-Za-z0-9._-]+)?$", max_length=300)
    voice: str = Field(min_length=1, max_length=100)
    instructions: str = Field(max_length=100_000)

    def start(self) -> dict:
        return {
            "type": "session.start",
            "session": {
                "model": self.model,
                "instructions": self.instructions,
                "audio": {"format": _PCM, "output": {"voice": self.voice}},
                "delegation": {"type": "client"},
                "store": False,
            },
        }

    def ready(self, event: dict) -> bool:
        match event:
            case {"type": "session.started", "session": {"id": str(key)} as session} if key:
                delegation = session.get("delegation")
                audio = session.get("audio", {})
                return (
                    session.get("status", "active") == "active"
                    and session.get("model", self.model) == self.model
                    and session.get("store", False) is False
                    and (
                        delegation is None
                        or isinstance(delegation, dict) and delegation.get("type") == "client"
                    )
                    and isinstance(audio, dict)
                    and audio.get("format", _PCM) == _PCM
                )
        return False


async def _reject_redirect(_session, _context, _params) -> None:
    raise ProviderError("Live redirect rejected", code="provider.requestFailed")


@asynccontextmanager
async def _transport(timeout: float) -> AsyncIterator[None]:
    try:
        async with asyncio.timeout(timeout):
            yield
    except TimeoutError:
        raise ProviderError("Live operation timed out", code="provider.timeout") from None
    except (aiohttp.ClientError, OSError) as exc:
        status = exc.status if isinstance(exc, aiohttp.WSServerHandshakeError) else None
        logger.warning("Live transport failed: status=%s exception=%s", status, type(exc).__name__)
        raise ProviderError("Live transport failed", status_code=status) from None


class LiveSocket:
    """One reader and ordered writers. Always await close(), even after a provider error."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse, resources: AsyncExitStack):
        self._ws = ws
        self._resources = resources
        self._reader = asyncio.Lock()
        self._writer = asyncio.Lock()
        self._closing = False
        self.usage_seconds: int | None = None
        self.finalized = False

    @classmethod
    async def connect(
        cls, *, api_key: str, model: str, voice: str, instructions: str
    ) -> Self:
        if not api_key or not api_key.isascii() or not api_key.isprintable():
            raise ProviderError("Invalid Live API key", code="provider.notConnected")
        headers = _ENDPOINT.headers(api_key)
        try:
            config = _Config(model=model, voice=voice, instructions=instructions)
        except ValidationError:
            raise ProviderError("Invalid Live settings", code="provider.configurationInvalid") from None

        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_reject_redirect)
        async with _transport(30), AsyncExitStack() as stack:
            client = await stack.enter_async_context(
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=None, connect=15), trace_configs=[trace]
                )
            )
            ws = await stack.enter_async_context(
                client.ws_connect(
                    "wss://api.openai.com/v1/live/sessions",
                    headers=headers,
                    heartbeat=15,
                    max_msg_size=MAX_MESSAGE_BYTES,
                    timeout=aiohttp.ClientWSTimeout(ws_close=2),
                )
            )
            socket = cls(ws, stack)
            await socket._write(config.start())
            if not config.ready(await socket.receive()):
                raise ProviderError("Invalid Live startup", code="provider.invalidResponse")
            socket._resources = stack.pop_all()
            return socket

    async def send_pcm(self, pcm24: bytes) -> None:
        """Send complete raw mono PCM16LE samples at 24 kHz, paced by the caller."""
        if not pcm24 or len(pcm24) % 2 or len(pcm24) > MAX_MESSAGE_BYTES * 3 // 4:
            raise ProviderError("Invalid Live PCM chunk", code="provider.configurationInvalid")
        await self._write({
            "type": "session.input_audio.append",
            "audio": base64.b64encode(pcm24).decode("ascii"),
        })

    async def send(self, event: dict) -> None:
        """Send host commands only. For spoken results use session.commentary.append
        with a unique event_id, delegation_id from event.delegation.id and string content.
        Use session.thinking.append for background context (delegation_id may be null).
        """
        if event.get("type") not in (
            "session.input_audio.mute",
            "session.input_audio.unmute",
            "session.commentary.append",
            "session.thinking.append",
            "session.instructions.append",
        ):
            raise ProviderError("Unsupported Live command", code="provider.configurationInvalid")
        await self._write(event)

    async def _write(self, event: dict) -> None:
        async with _transport(_WRITE_TIMEOUT), self._writer:
            if self._ws.closed or self.finalized or (self._closing and event["type"] != "session.close"):
                raise ProviderError("Live session ended", code="provider.requestFailed")
            try:
                data = json.dumps(event, allow_nan=False, separators=(",", ":"))
            except (TypeError, ValueError, RecursionError):
                raise ProviderError("Invalid Live command", code="provider.configurationInvalid") from None
            if len(data) > MAX_MESSAGE_BYTES:
                raise ProviderError("Live command too large", code="provider.configurationInvalid")
            await self._ws.send_str(data)

    async def receive(self) -> dict:
        async with _transport(90), self._reader:
            if self.finalized:
                raise ProviderError("Live session ended", code="provider.requestFailed")
            message = await self._ws.receive()
            if message.type != aiohttp.WSMsgType.TEXT:
                raise ProviderError("Live stream interrupted", code="provider.requestFailed")
            try:
                event = json.loads(message.data)
            except (ValueError, RecursionError):
                raise ProviderError("Malformed Live event", code="provider.invalidResponse") from None
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ProviderError("Invalid Live event", code="provider.invalidResponse")
            kind = event["type"]
            if kind == "error":
                raise ProviderError("Live command failed", code="provider.requestFailed")
            if kind in ("session.usage.updated", "session.closed"):
                usage = event.get("usage")
                seconds = usage.get("seconds") if isinstance(usage, dict) else None
                if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 0:
                    raise ProviderError("Invalid Live usage", code="provider.invalidResponse")
                self.usage_seconds = seconds
                self.finalized = kind == "session.closed"
            return event

    async def close(self) -> None:
        """Drain final usage even if the caller has already stopped its receive loop."""
        if self._closing:
            return
        self._closing = True
        try:
            async with _transport(_FINALIZE_TIMEOUT):
                if not self.finalized and not self._ws.closed:
                    await self._write({"type": "session.close"})
                    while not self.finalized:
                        await self.receive()
        except ProviderError:
            pass  # An outstanding reader may have received session.closed first.
        finally:
            if not self.finalized:
                logger.warning("Live final usage unconfirmed")
            await self._resources.aclose()

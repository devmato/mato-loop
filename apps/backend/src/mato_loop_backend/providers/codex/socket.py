"""Session-bound Responses sockets. Checkpoints retain fingerprints, never replay authority."""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp

from mato_loop_backend.providers.base import ProviderError


def _digest(value: Any) -> bytes:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).digest()


def _fingerprint(item: dict) -> bytes:
    if item.get("role") == "assistant" and item.get("type") in (None, "message") and isinstance(item.get("content"), list):
        # Output annotations and log probabilities are not part of the assistant text replay.
        item = {**item, "content": [
            {key: value for key, value in part.items() if key not in {"annotations", "logprobs"}}
            if isinstance(part, dict) and part.get("type") == "output_text" else part
            for part in item["content"]
        ]}
        if item.get("type") == "message":
            item.pop("type")
    if item.get("type") == "function_call" and isinstance(item.get("arguments"), str):
        try:
            item = {**item, "arguments": json.loads(item["arguments"])}
        except ValueError:
            pass
    return _digest(item)


@dataclass
class Channel:
    client: aiohttp.ClientSession
    ws: aiohttp.ClientWebSocketResponse
    invariant: bytes
    prefix: list[bytes]
    response_id: str | None
    expiry: asyncio.TimerHandle | None = None


_idle: dict[bytes, Channel] = {}


class RetryOverHttp(ProviderError):
    """The socket was explicitly rejected. Charge HTTP to the next attempt."""


async def close_idle() -> None:
    channels = list(_idle.values())
    _idle.clear()
    for channel in channels:
        if channel.expiry:
            channel.expiry.cancel()
        await channel.client.close()


def _expire(key: bytes, channel: Channel) -> None:
    if _idle.get(key) is channel:
        _idle.pop(key)
        if channel.expiry:
            channel.expiry.cancel()
        asyncio.create_task(channel.client.close())


async def events(
    *,
    url: str,
    headers: dict,
    scope: dict,
    body: dict,
    timeout: float,
    replay: Callable,
    diagnostic: dict | None = None,
    on_response_headers: Callable[[Mapping[str, str]], None] | None = None,
    on_rate_limits: Callable[[Mapping[str, object]], Awaitable[None]] | None = None,
) -> AsyncIterator[dict]:
    key = _digest([url, scope, {k: v for k, v in headers.items() if k != "x-codex-turn-state"}])
    invariant = _digest({k: v for k, v in body.items() if k != "input"})
    history = [_fingerprint(item) for item in body["input"]]
    channel = _idle.pop(key, None)
    message = {**body, "type": "response.create"}
    if channel:
        if channel.expiry:
            channel.expiry.cancel()
        n = len(channel.prefix)
        if (
            not channel.ws.closed
            and channel.response_id
            and channel.invariant == invariant
            and n < len(history)
            and history[:n] == channel.prefix
        ):
            message.update(input=body["input"][n:], previous_response_id=channel.response_id)
        elif channel.ws.closed:
            await channel.client.close()
            channel = None
    client = channel.client if channel else aiohttp.ClientSession(trust_env=True)
    retained = started = False
    stage = "connect"
    begin = time.monotonic()
    ws = None
    reused = channel is not None
    close_code = None
    try:
        async with asyncio.timeout(timeout):
            ws = (
                channel.ws
                if channel
                else await client.ws_connect(
                    url.replace("https://", "wss://", 1),
                    max_msg_size=16 << 20,
                    headers={**headers, "OpenAI-Beta": "responses_websockets=2026-02-06"},
                )
            )
            stage = "send"
            await ws.send_json(message)
            stage = "receive"
            async for frame in ws:
                if diagnostic is not None:
                    diagnostic["receivedEvent"] = True
                if frame.type != aiohttp.WSMsgType.TEXT:
                    if frame.type == aiohttp.WSMsgType.ERROR and isinstance(frame.data, Exception):
                        raise frame.data
                    raise ProviderError("Unexpected provider frame", code="provider.invalidResponse")
                event = json.loads(frame.data)
                if not isinstance(event, dict):
                    raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
                kind = event.get("type")
                if not isinstance(kind, str) and not event.get("error"):
                    raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
                if kind == "error" or event.get("error"):
                    error = event.get("error") or event
                    if not started and isinstance(error, dict) and error.get("code") in {
                        "previous_response_not_found",
                        "websocket_connection_limit_reached",
                    }:
                        raise RetryOverHttp("Provider rejected socket continuation", code="provider.connectionInterrupted")
                    from mato_loop_backend.providers.openai_compatible import (
                        _failed_response_error,
                        _provider_error_code,
                    )

                    if _provider_error_code(error):
                        raise _failed_response_error({"error": error}, redact_errors=True)
                    raise ProviderError(
                        "Provider rejected WebSocket request", code="provider.invalidResponse"
                    )
                if kind == "codex.rate_limits":
                    if on_rate_limits is None:
                        yield event
                    else:
                        await on_rate_limits(event)
                    continue
                if kind in {"response.metadata", "codex.response.metadata"}:
                    # Routing metadata does not indicate that generation has started.
                    metadata_headers = event.get("headers")
                    if on_response_headers and isinstance(metadata_headers, dict):
                        for name, value in metadata_headers.items():
                            if (name.lower() == "x-codex-turn-state" and isinstance(value, str)
                                    and value.isascii() and value.isprintable() and value == value.strip()):
                                on_response_headers({"x-codex-turn-state": value})
                                break
                    continue
                started = True
                if kind == "response.completed":
                    response = event.get("response") or {}
                    output = response.get("output") or []
                    items = replay(output)
                    # Do not silently drop unsupported output, refusals, phases or reasoning on continuation.
                    replayable = (
                        response.get("id")
                        and items
                        and len(items) == len(output)
                        and all(
                            x.get("phase") in (None, "final_answer", "commentary")
                            and (
                                x.get("type") != "message"
                                or all(p.get("type") == "output_text" for p in x.get("content", []))
                            )
                            for x in output
                        )
                    )
                    # Full input without a previous response starts an independent chain on this socket.
                    if response.get("id"):
                        channel = Channel(
                            client,
                            ws,
                            invariant,
                            history + [_fingerprint(x) for x in items] if replayable else [],
                            response["id"] if replayable else None,
                        )
                        if key in _idle:
                            _expire(key, _idle[key])
                        if len(_idle) >= 32:
                            oldest = next(iter(_idle))
                            _expire(oldest, _idle[oldest])
                        _idle[key] = channel
                        channel.expiry = asyncio.get_running_loop().call_later(
                            180, _expire, key, channel
                        )
                        retained = True
                yield event
                if kind in {"response.completed", "response.incomplete", "response.failed"}:
                    return
            if diagnostic is not None and (cause := ws.exception()) is not None:
                diagnostic["exceptionClass"] = type(cause).__name__
            raise ConnectionError("Socket closed before a terminal event")
    except (aiohttp.ClientError, aiohttp.WebSocketError, OSError, ValueError) as exc:
        close_code = exc.code if isinstance(exc, aiohttp.WebSocketError) else ws.close_code if ws is not None else None
        logging.getLogger(__name__).warning(
            "Codex WebSocket failure: stage=%s reused=%s input=%s receivedEvent=%s exception=%s close=%s elapsedMs=%d",
            stage, channel is not None, "delta" if "previous_response_id" in message else "full", started,
            type(exc).__name__, close_code, (time.monotonic() - begin) * 1000,
        )
        if isinstance(exc, aiohttp.WSServerHandshakeError):
            if diagnostic is not None:
                diagnostic["statusCode"] = exc.status
            if 200 <= exc.status < 300 or exc.status in {404, 405, 426}:
                raise RetryOverHttp("WebSocket upgrade unavailable", code="provider.connectionInterrupted") from exc
            raise ProviderError("Provider rejected handshake", status_code=exc.status) from exc
        if isinstance(exc, (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch)):
            raise ProviderError("Unable to verify provider connection", code="provider.requestFailed") from exc
        if close_code == 1009:
            raise ProviderError("Provider frame too large", code="provider.responseTooLarge") from exc
        if isinstance(exc, ValueError) or close_code in {1002, 1003, 1007, 1008}:
            raise ProviderError("Invalid provider stream", code="provider.invalidResponse") from exc
        code = "provider.timeout" if isinstance(exc, TimeoutError) else "provider.connectionInterrupted"
        raise ProviderError("Provider stream interrupted", code=code) from exc
    finally:
        if diagnostic is not None:
            diagnostic.setdefault("receivedEvent", False)
            diagnostic.update(transport="websocket", stage=stage, reused=reused,
                              inputMode="delta" if "previous_response_id" in message else "full",
                              closeCode=close_code or (ws.close_code if ws is not None else None))
        if not retained:
            await client.close()

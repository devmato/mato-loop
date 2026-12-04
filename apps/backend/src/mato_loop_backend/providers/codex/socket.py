"""Session-bound Responses sockets. Checkpoints retain fingerprints, never replay authority."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from mato_loop_backend.providers.base import ProviderError


def _digest(value: Any) -> bytes:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).digest()


def _fingerprint(item: dict) -> bytes:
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
    fallback: Callable,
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
    retained = started = sent = rejected = False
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
            # A failed write can still have reached the provider. Never send it twice.
            sent = True
            await ws.send_json(message)
            async for frame in ws:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    break
                event = json.loads(frame.data)
                if not isinstance(event, dict):
                    raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
                kind = event.get("type")
                if kind == "error" or event.get("error"):
                    error = event.get("error") or event
                    if not started and isinstance(error, dict) and error.get("code") in {
                        "previous_response_not_found",
                        "websocket_connection_limit_reached",
                    }:
                        rejected = True
                        break
                    from mato_loop_backend.providers.openai_compatible import (
                        _failed_response_error,
                        _provider_error_code,
                    )

                    if _provider_error_code(error):
                        raise _failed_response_error({"error": error}, redact_errors=True)
                    raise ProviderError(
                        "Provider rejected WebSocket request", code="provider.invalidResponse"
                    )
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
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as exc:
        if started or sent:
            raise ProviderError(
                "Provider stream interrupted", code="provider.invalidResponse"
            ) from exc
    finally:
        if not retained:
            await client.close()
    if started or (sent and not rejected):
        raise ProviderError("Provider stream interrupted", code="provider.invalidResponse")
    async for event in fallback():
        yield event

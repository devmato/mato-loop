"""Session-bound Responses sockets. Checkpoints retain fingerprints, never replay authority."""

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

import aiohttp

from mato_loop_backend.providers.base import (
    ProviderError,
    parse_provider_object,
    parse_tool_arguments,
)
from mato_loop_backend.providers.openai_compatible import (
    completed_output,
    record_completed_item,
    terminal_output,
    terminal_response,
)

_TURN_STATE = "x-codex-turn-state"
IDLE_TIMEOUT_SECONDS = 180
_MAX_IDLE = 32
_MAX_SOCKET_AGE = 55 * 60
_END_FRAMES = {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED}
# Same continuation properties as Codex rust-v0.174.0. Delivery options and
# per-frame routing metadata do not change the referenced response context.
_CONTINUATION_FIELDS = (
    "model", "tools", "tool_choice", "parallel_tool_calls", "reasoning", "store",
    "stream", "include", "service_tier", "prompt_cache_key", "prompt_cache_options", "text",
)
_TRANSIENT_SOCKET_STATUS = {
    "policy_capacity_unavailable": 503,
    "server_is_overloaded": 503,
    "slow_down": 429,
}
_FINAL_SOCKET_ERRORS = {
    "authentication_error", "billing_error", "content_filter", "insufficient_quota",
    "invalid_api_key", "invalid_prompt", "invalid_request_error", "invalid_value",
    "missing_required_parameter", "model_not_found", "not_found_error", "permission_error",
    "previous_response_not_found", "request_too_large", "unsupported_value",
    "websocket_connection_limit_reached",
}


def _digest(value: Any) -> bytes:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).digest()


def _normalized_output(item: dict) -> dict:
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
        arguments, status = parse_tool_arguments(item["arguments"])
        if status == "parsed":
            item = {**item, "arguments": arguments}
    return item


def _output_fingerprint(item: dict) -> bytes:
    return _digest(_normalized_output(item))


def _item_kind(item: dict) -> str:
    kind = item.get("role") or item.get("type")
    return kind if kind in ("assistant", "user", "developer", "reasoning", "function_call", "function_call_output") else "other"


@dataclass(slots=True)
class _CallFields:
    fields: dict[str, bytes]
    arguments: dict[bytes, bytes] | None


def _call_fields(item: dict) -> _CallFields:
    keys = ("phase", "content") if item.get("role") == "assistant" else ("name", "call_id", "arguments")
    fields = {key: _digest(item[key]) for key in keys if key in item}
    rest = {key: value for key, value in item.items() if key not in fields and key != "type"}
    if rest:
        fields["other"] = _digest(rest)
    # Even argument keys can contain private text. Keep only bounded fingerprints.
    args = item.get("arguments")
    arguments = None
    if isinstance(args, dict) and len(args) <= 64:
        arguments = {_digest(key): _digest(value) for key, value in args.items()}
    return _CallFields(fields, arguments)


def _checkpoint_item(item: dict, *, details: bool = True) -> tuple[bytes, str, _CallFields | None]:
    normalized = _normalized_output(item)
    kind = _item_kind(item)
    return _digest(normalized), kind, _call_fields(normalized) if details and kind in ("function_call", "assistant") else None


@dataclass
class Channel:
    client: aiohttp.ClientSession
    ws: aiohttp.ClientWebSocketResponse
    invariant: bytes
    prefix: list[bytes]
    output: list[tuple[bytes, str, _CallFields | None]]
    response_id: str | None
    opened_at: float
    checkpoint_blocker: str | None = None
    expiry: asyncio.TimerHandle | None = None
    reader: asyncio.Task[aiohttp.WSMessage | None] | None = None

    def continuation_blocker(
        self, invariant: bytes, history: list[bytes], items: list[dict], diagnostic: dict | None, *, tools=(),
    ) -> str | None:
        if not self.response_id:
            return self.checkpoint_blocker or "noCheckpoint"
        if self.invariant != invariant:
            return "requestChanged"
        end = len(self.prefix)
        start = end - len(self.output)
        if len(history) < end or history[:start] != self.prefix[:start]:
            return "prefixChanged"
        # Only the last generated output can need projection. Earlier input must match as sent.
        if history[start:end] != self.prefix[start:]:
            call_index = 0
            for index, (fingerprint, kind, previous) in enumerate(self.output):
                if kind == "function_call":
                    call_index += 1
                item = items[start + index]
                normalized = _normalized_output(item)
                if _digest(normalized) == fingerprint:
                    continue
                if diagnostic is not None:
                    current_kind = _item_kind(item)
                    difference = {
                        "position": index + 1, "previousItemKind": kind, "currentItemKind": current_kind,
                    }
                    if previous is not None and current_kind == kind:
                        current = _call_fields(normalized)
                        if kind == "function_call":
                            difference["functionCallIndex"] = call_index
                        difference["changedFields"] = sorted(
                            key for key in previous.fields.keys() | current.fields.keys()
                            if previous.fields.get(key) != current.fields.get(key)
                        )
                        if difference["changedFields"] == ["arguments"]:
                            _describe_arguments(difference, tools, item.get("name"), previous.arguments, current.arguments)
                    diagnostic["outputDifference"] = difference
                return "outputChanged"
            if diagnostic is not None:
                diagnostic["replayEncodingChanged"] = True
        return None


def _describe_arguments(difference, tools, name, before, after):
    if not name or before is None or after is None:
        return
    tool = next((t for t in tools if isinstance(t, dict) and t.get("name") == name), None)
    if not tool or not isinstance(tool.get("parameters"), dict):
        return
    difference["toolName"] = tool["name"]
    changed = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    changes = {}
    for field in tool["parameters"].get("properties") or {}:
        key = _digest(field)
        if key in changed and len(field) <= 64 and field.isascii() and field.isidentifier():
            changes[field] = "added" if key not in before else "removed" if key not in after else "changed"
            changed.remove(key)
            if len(changes) == 8:
                break
    difference["argumentChanges"] = changes
    if changed:
        difference["omittedArgumentCount"] = len(changed)


_idle: dict[bytes, Channel] = {}
_active: Counter[bytes] = Counter()
# One-shot diagnostic hints only. Never keep a discarded socket or checkpoint alive.
_losses: dict[bytes, tuple[str, int | None]] = {}


def _record_loss(key: bytes, reason: str, code: int | None = None) -> None:
    _losses.pop(key, None)
    if len(_losses) >= _MAX_IDLE:
        _losses.pop(next(iter(_losses)))
    _losses[key] = reason, code


class RetryOverHttp(ProviderError):
    """The socket request was rejected or never sent. Use HTTP on the next attempt."""


class RetrySocketOnce(ProviderError):
    """An unclassified failure interrupted an active Responses WebSocket stream."""


class HandshakeRejected(ProviderError):
    """The upgrade failed before a model request could be sent."""


async def close_idle() -> None:
    channels = list(_idle.values())
    _idle.clear()
    _losses.clear()
    for channel in channels:
        await _close_channel(channel)


async def _close_channel(channel: Channel) -> None:
    if channel.expiry:
        channel.expiry.cancel()
    try:
        if channel.reader:
            channel.reader.cancel()
            await asyncio.gather(channel.reader, return_exceptions=True)
    finally:
        await channel.client.close()


async def _watch_idle(key: bytes, channel: Channel) -> aiohttp.WSMessage | None:
    frame = None
    try:
        # aiohttp also handles ping/pong and close inside receive().
        frame = await channel.ws.receive()
        return frame
    except (aiohttp.ClientError, aiohttp.WebSocketError, OSError):
        if _idle.get(key) is not channel:
            raise
        return None
    finally:
        if _idle.get(key) is channel:
            _idle.pop(key)
            code = channel.ws.close_code
            if frame is None or frame.type == aiohttp.WSMsgType.ERROR or code == 1006:
                reason = "idleError"
            elif frame.type in _END_FRAMES:
                reason = "idleClosed"
                if frame.type == aiohttp.WSMsgType.CLOSE and isinstance(frame.data, int):
                    code = frame.data
            else:
                reason = "idleUnexpectedFrame"
            _record_loss(key, reason, code)
            if channel.expiry:
                channel.expiry.cancel()
            await channel.client.close()


async def _frames(ws: aiohttp.ClientWebSocketResponse, channel: Channel | None, timeout: float) -> AsyncIterator[aiohttp.WSMessage]:
    while True:
        # Bound each receive, never the whole generation or the consumer of a yielded frame.
        async with asyncio.timeout(timeout):
            if channel and channel.reader:
                # Hand off the outstanding receive without starting a second reader.
                frame = await channel.reader
                channel.reader = None
            else:
                frame = await ws.receive()
        if frame is None or frame.type in _END_FRAMES:
            return
        yield frame


def _expire(key: bytes, channel: Channel, reason: str | None = None) -> None:
    if _idle.get(key) is channel:
        _idle.pop(key)
        if reason:
            _record_loss(key, reason)
        asyncio.create_task(_close_channel(channel))


def _replay_reasoning(terminal: list, completed: list) -> list:
    # Completion can re-encrypt an item that was already emitted by output_item.done.
    # Only use a unique matching reasoning ID and preserve every other terminal field.
    encrypted: dict[str, Any] = {}
    for item in completed:
        if isinstance(item, dict) and item.get("type") == "reasoning" and isinstance(item.get("id"), str):
            item_id = item["id"]
            encrypted[item_id] = None if item_id in encrypted else item.get("encrypted_content")
    return [
        {**item, "encrypted_content": encrypted[item["id"]]}
        if isinstance(item, dict) and item.get("type") == "reasoning" and item.get("encrypted_content")
        and isinstance(item.get("id"), str) and encrypted.get(item["id"])
        else item
        for item in terminal
    ]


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
    copilot = scope.get("adapterType") == "github-copilot"
    handshake = {k: v for k, v in headers.items() if k.lower() != _TURN_STATE}
    message = {**body, "type": "response.create"}
    if copilot:
        # Initiator changes between the user request and its tool continuations.
        message["initiator"] = handshake.pop("X-Initiator", "agent")
        message.pop("stream", None)
    else:
        handshake["OpenAI-Beta"] = "responses_websockets=2026-02-06"
    key = _digest([url, scope, handshake])
    invariant = _digest([body.get(field) for field in _CONTINUATION_FIELDS])
    history = [_digest(item) for item in body["input"]]
    channel = _idle.pop(key, None)
    if not copilot and (token := headers.get(_TURN_STATE)):
        message["client_metadata"] = {**(body.get("client_metadata") or {}), _TURN_STATE: token}
    blocker, previous_code = _losses.pop(key, ("noMatchingConnection", None))
    if not channel and blocker in ("noMatchingConnection", "connectionDiscarded"):
        if key in _active:
            blocker = "connectionInUse"
        elif diagnostic and diagnostic.get("attempt", 1) > 1:
            blocker = "retryWithoutConnection"
    if channel and (channel.ws.closed or time.monotonic() - channel.opened_at >= _MAX_SOCKET_AGE):
        blocker = "connectionClosed" if channel.ws.closed else "connectionAgeLimit"
        previous_code = channel.ws.close_code
        await _close_channel(channel)
        channel = None
    if channel:
        if channel.expiry:
            channel.expiry.cancel()
        blocker = channel.continuation_blocker(invariant, history, body["input"], diagnostic, tools=body.get("tools") or ())
        if blocker is None:
            message.update(input=body["input"][len(channel.prefix):], previous_response_id=channel.response_id)
    if blocker and diagnostic is not None:
        diagnostic["continuationBlockedBy"] = blocker
        if isinstance(previous_code, int) and 1000 <= previous_code <= 4999:
            # closeCode describes the current attempt, not the retired connection.
            diagnostic["previousCloseCode"] = int(previous_code)
    trace_configs = []
    if copilot and channel is None:
        trace = aiohttp.TraceConfig()

        async def reject_redirect(*_args: Any) -> None:
            raise ProviderError("Unexpected Copilot WebSocket redirect", code="provider.invalidResponse")

        trace.on_request_redirect.append(reject_redirect)
        trace_configs.append(trace)
    client = channel.client if channel else aiohttp.ClientSession(trust_env=True, trace_configs=trace_configs)
    retained = started = False
    discard_reason = "connectionDiscarded"
    stage = "connect"
    begin = time.monotonic()
    ws = None
    reused = channel is not None
    close_code = None
    done: dict[int, dict] = {}
    saw_output = False
    track_active = key in _active or len(_active) < _MAX_IDLE
    if track_active:
        _active[key] += 1
    try:
        async with asyncio.timeout(timeout):
            ws = (
                channel.ws
                if channel
                else await client.ws_connect(
                    url.replace("https://", "wss://", 1),
                    max_msg_size=16 << 20,
                    headers=handshake,
                )
            )
            opened_at = channel.opened_at if channel else time.monotonic()
            stage = "send"
            await ws.send_json(message)
        stage = "receive"
        async with aclosing(_frames(ws, channel, timeout)) as frames:
            async for frame in frames:
                if diagnostic is not None:
                    diagnostic["receivedEvent"] = True
                if frame.type != aiohttp.WSMsgType.TEXT:
                    if frame.type == aiohttp.WSMsgType.ERROR and isinstance(frame.data, Exception):
                        raise frame.data
                    raise ProviderError("Unexpected provider frame", code="provider.invalidResponse")
                event = parse_provider_object(frame.data)
                kind = event.get("type")
                if not isinstance(kind, str) and not event.get("error"):
                    raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
                if kind in ("error", "response.failed") or event.get("error"):
                    terminal = kind == "response.failed"
                    response = event.get("response") if terminal else event
                    error = response.get("error", response if not terminal else None) if isinstance(response, dict) else None
                    if diagnostic is not None:
                        diagnostic["providerEvent"] = "response.failed" if terminal else "error"
                    if not isinstance(error, dict) or (
                        error.get("code") is not None and type(error["code"]) not in (str, int)
                    ) or (error.get("type") is not None and not isinstance(error["type"], str)):
                        raise ProviderError("Invalid provider error event", code="provider.invalidResponse")
                    if not terminal and not started and error.get("code") in (
                        "previous_response_not_found",
                        "websocket_connection_limit_reached",
                    ):
                        raise RetryOverHttp(
                            "Provider rejected socket continuation", code="provider.connectionInterrupted",
                            provider_error=error,
                        )
                    from mato_loop_backend.providers.openai_compatible import (
                        _failed_response_error,
                        _retry_after,
                    )

                    codex = scope.get("adapterType") == "openai-codex"
                    code = error.get("code")
                    status = event.get("status")
                    if type(status) is not int or not 400 <= status <= 599:
                        status = code if type(code) is int and 400 <= code <= 599 else None
                    if status is None:
                        status = _TRANSIENT_SOCKET_STATUS.get(code)
                    retry_after = None
                    for headers in (error.get("headers"), event.get("headers")):
                        if isinstance(headers, dict):
                            retry_after = next((
                                _retry_after(value) for name, value in headers.items()
                                if name.lower() == "retry-after" and isinstance(value, str) and len(value) <= 128
                            ), None)
                            if retry_after is not None:
                                break
                    failure = _failed_response_error(
                        {"error": error}, redact_errors=True, status_code=status, retry_after=retry_after,
                    )
                    if (not terminal and not started and codex and failure.code is None
                            and failure.status_code is None and "previous_response_id" in message
                            and error.get("type") == "invalid_request_error" and error.get("code") is None
                            and error.get("param") in (None, "previous_response_id")):
                        raise RetryOverHttp(
                            "Provider rejected socket continuation", code="provider.connectionInterrupted",
                            provider_error=error,
                        )
                    labels = (code, error.get("type"))
                    if (started and failure.code is None and failure.status_code is None
                            and error.get("param") is None
                            and any(isinstance(label, str) and label and label != "error" for label in labels)
                            and not any(label in _FINAL_SOCKET_ERRORS for label in labels)):
                        raise RetrySocketOnce("Provider response failed", retry_after=retry_after, provider_error=error)
                    raise failure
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
                            if (name.lower() == _TURN_STATE and isinstance(value, str)
                                    and value.isascii() and value.isprintable() and value == value.strip()):
                                on_response_headers({_TURN_STATE: value})
                                break
                    continue
                started = True
                if kind == "response.output_item.done":
                    record_completed_item(done, event)
                elif isinstance(kind, str) and kind.startswith((
                    "response.output_", "response.function_call_", "response.reasoning_",
                )):
                    saw_output = True
                if kind == "response.completed":
                    response = terminal_response(event)
                    # The terminal frame can contain just the ID and usage. Codex
                    # takes the prior response items from the completed stream events.
                    terminal_items = terminal_output(response)
                    completed_items = completed_output(done, terminal_output=terminal_items)
                    output = completed_items or terminal_items
                    items = replay(output)
                    normalized = _replay_reasoning(terminal_items, completed_items) if completed_items else terminal_items
                    terminal_matches = not completed_items or not terminal_items or (
                        len(normalized) == len(items)
                        and [_output_fingerprint(item) for item in replay(normalized)] == [_output_fingerprint(item) for item in items]
                    )
                    # Check both views when present. A delta must not retain output
                    # that the current authorized projection did not replay.
                    replayable = (
                        response.get("id")
                        and not response.get("error") and not response.get("incomplete_details")
                        and (items or not saw_output)
                        and len(items) == len(output)
                        and terminal_matches
                        and all(
                            x.get("phase") in (None, "final_answer", "commentary")
                            and (
                                x.get("type") != "message"
                                or all(p.get("type") == "output_text" for p in x.get("content", []))
                            )
                            for x in (*completed_items, *terminal_items)
                        )
                    )
                    rejection = None
                    if not replayable:
                        rejection = "outputViewsDiffer" if not terminal_matches else "outputNotReplayable"
                    if diagnostic is not None:
                        diagnostic["checkpointRetained"] = bool(replayable)
                        if rejection:
                            diagnostic["checkpointBlockedBy"] = rejection
                    # Full input without a previous response starts an independent chain on this socket.
                    if response.get("id"):
                        if replayable and normalized != terminal_items:
                            # The parser and the checkpoint must see the same replayable reasoning.
                            event = {**event, "response": {**response, "output": normalized}}
                        if replayable and "pseudonymizationKey" in scope:
                            # Match ProviderService's protected replay only after comparing both output views.
                            # Never relax comparisons of actual request history or opaque reasoning.
                            items = [
                                {**item, "summary": []} if item.get("type") == "reasoning" else item
                                for item in items
                            ]
                        channel = Channel(
                            client,
                            ws,
                            invariant,
                            history + [_digest(x) for x in items] if replayable else [],
                            [_checkpoint_item(x, details=diagnostic is not None) for x in items] if replayable else [],
                            response["id"] if replayable else None,
                            opened_at,
                            checkpoint_blocker=rejection,
                        )
                        if key in _idle:
                            _expire(key, _idle[key])
                        if len(_idle) >= _MAX_IDLE:
                            oldest = next(iter(_idle))
                            _expire(oldest, _idle[oldest], "poolEvicted")
                        _losses.pop(key, None)
                        _idle[key] = channel
                        channel.expiry = asyncio.get_running_loop().call_later(
                            IDLE_TIMEOUT_SECONDS, _expire, key, channel, "idleTimeout"
                        )
                        channel.reader = asyncio.create_task(_watch_idle(key, channel))
                        retained = True
                yield event
                if kind in {"response.completed", "response.incomplete", "response.failed"}:
                    return
            if diagnostic is not None and (cause := ws.exception()) is not None:
                diagnostic["exceptionClass"] = type(cause).__name__
            raise ConnectionError("Socket closed before a terminal event")
    except asyncio.CancelledError:
        discard_reason = "streamCancelled"
        raise
    except (aiohttp.ClientError, aiohttp.WebSocketError, OSError, ValueError) as exc:
        close_code = exc.code if isinstance(exc, aiohttp.WebSocketError) else ws.close_code if ws is not None else None
        logging.getLogger(__name__).warning(
            "Responses WebSocket failure: stage=%s reused=%s input=%s receivedEvent=%s exception=%s close=%s elapsedMs=%d",
            stage, channel is not None, "delta" if "previous_response_id" in message else "full", started,
            type(exc).__name__, close_code, (time.monotonic() - begin) * 1000,
        )
        if isinstance(exc, aiohttp.WSServerHandshakeError):
            if diagnostic is not None:
                diagnostic["statusCode"] = exc.status
            if 200 <= exc.status < 300 or exc.status in {404, 405, 426}:
                raise RetryOverHttp(
                    "WebSocket upgrade unavailable", code="provider.connectionInterrupted",
                    status_code=404 if copilot and exc.status == 404 else None,
                ) from exc
            raise HandshakeRejected("Provider rejected handshake", status_code=exc.status) from exc
        if isinstance(exc, (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch)):
            raise ProviderError("Unable to verify provider connection", code="provider.requestFailed") from exc
        if copilot and stage == "connect" and isinstance(exc, (aiohttp.ClientConnectionError, OSError)):
            raise RetryOverHttp("WebSocket connection unavailable", code="provider.connectionInterrupted") from exc
        if close_code == 1009:
            raise ProviderError("Provider frame too large", code="provider.responseTooLarge") from exc
        if isinstance(exc, ValueError) or close_code in {1002, 1003, 1007, 1008}:
            raise ProviderError("Invalid provider stream", code="provider.invalidResponse") from exc
        code = "provider.timeout" if isinstance(exc, TimeoutError) else "provider.connectionInterrupted"
        raise ProviderError("Provider stream interrupted", code=code) from exc
    finally:
        if track_active:
            _active[key] -= 1
            if not _active[key]:
                del _active[key]
        if diagnostic is not None:
            diagnostic.setdefault("receivedEvent", False)
            diagnostic["responseStarted"] = started
            diagnostic.update(transport="websocket", stage=stage, reused=reused,
                              inputMode="delta" if "previous_response_id" in message else "full",
                              closeCode=close_code or (ws.close_code if ws is not None else None))
        if not retained:
            if ws is not None and key not in _idle and key not in _active:
                _record_loss(key, discard_reason)
            if channel:
                await _close_channel(channel)
            else:
                await client.close()

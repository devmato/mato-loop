"""Anthropic Messages transport; tools are executed by MatoLoop."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import httpx

from mato_loop_backend import __version__
from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderRequest,
    ProviderResult,
    ReasoningDeltaCallback,
    parse_provider_object,
    parse_tool_call,
    replay_data,
    same_tool_arguments,
    tool_arguments_json,
)
from mato_loop_backend.providers.minimax.models import MINIMAX_URLS, is_minimax
from mato_loop_backend.providers.openai_compatible import (
    DiscoveredModel,
    _check_media_request_size,
    _ensure_success,
    _media_by_message,
    _media_marker,
    _normalize_finish_reason,
    _public_reasoning,
    _sse_events,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from mato_loop_backend.providers.adapters import AdapterRuntime, ApiType, ProviderOperation
    from mato_loop_backend.settings.models import LlmProviderConfig

BASE_URL = "https://api.anthropic.com/v1"
REPLAY_KEY = "anthropic_replay"
DEFAULT_MAX_TOKENS = 4096
_NO_FORCED_TOOLS = re.compile(r"claude-(?:(?:opus|sonnet)-5-5|(?:fable|mythos)-5-[12])(?:-|$)")


def _headers(api_key: str | None) -> dict[str, str]:
    if not api_key:
        raise ProviderError("Anthropic API key is missing", code="provider.notConnected")
    return {"x-api-key": api_key, "anthropic-version": "2026-10-21", "User-Agent": f"MatoLoop/{__version__}"}


def compatible_headers(provider: LlmProviderConfig, api_key: str | None) -> dict[str, str]:
    headers = {"anthropic-version": "2023-06-01", "User-Agent": f"MatoLoop/{__version__}"}
    if api_key:
        if is_minimax(provider):
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            headers["x-api-key"] = api_key
    return headers


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _supported(value: Any) -> bool:
    return _object(value).get("supported") is True


def supports_system_updates(model: str) -> bool:
    # The Models API does not currently advertise this capability.
    if model.startswith(("claude-fable-", "claude-mythos-")):
        return model != "claude-mythos-preview"
    match = re.match(r"claude-(opus|sonnet|haiku)-(\d+)(?:-(\d{1,2})(?:-|$))?", model)
    if not match:
        return False
    family, major, minor = match.groups()
    return (int(major), int(minor or 0)) >= ((4, 8) if family == "opus" else (5, 5))


def _model(entry: dict[str, Any], *, official: bool = True) -> DiscoveredModel:
    capabilities = _object(entry.get("capabilities"))
    thinking = _object(_object(capabilities.get("thinking")).get("types"))
    adaptive = _supported(thinking.get("adaptive"))
    effort = _object(capabilities.get("effort"))
    input_limit = entry.get("max_input_tokens")
    output_limit = entry.get("max_tokens")
    modalities = ["text", *(kind for kind in ("image", "pdf") if _supported(capabilities.get(f"{kind}_input")))]
    if not official:
        input_limit = entry.get("max_input_tokens", entry.get("context_length"))
        output_limit = entry.get("max_output_tokens", output_limit)
        declared = entry.get("input_modalities")
        if isinstance(declared, list):
            modalities.extend(kind for kind in ("image", "video", "pdf") if kind in declared)
    return DiscoveredModel(
        id=entry["id"], name=entry.get("display_name", entry.get("name")),
        context_length=input_limit if type(input_limit) is int and input_limit > 1 else None,
        anthropic_max_output_tokens=output_limit if type(output_limit) is int and output_limit > 0 else None,
        supports_tools=True if official else entry.get("supports_tools"),
        supports_parallel_tool_calls=True if official else entry.get("supports_parallel_tool_calls"),
        input_modalities=modalities if official or len(modalities) > 1 or entry.get("input_modalities") else None,
        reasoning_efforts=[level for level in ("low", "medium", "high", "xhigh", "max") if _supported(effort.get(level))]
        if adaptive and _supported(effort) else [],
        anthropic_adaptive_thinking=adaptive,
        anthropic_disable_thinking=adaptive and _supported(thinking.get("disabled")),
    )


async def discover(
    runtime: AdapterRuntime, _db: AsyncSession, _provider: LlmProviderConfig, credential: Any | None, timeout: float,
) -> list[DiscoveredModel]:
    payload = runtime.read_credential(credential) if credential else {}
    return await discover_messages(BASE_URL, _headers(payload.get("api_key")), timeout, official=True)


async def discover_messages(
    base_url: str, headers: dict[str, str], timeout: float, *, official: bool = False,
) -> list[DiscoveredModel]:
    params = {"lifecycle[]": "active", "limit": "100"} if official else {}
    models = []
    cursors: set[str] = set()
    async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=False) as client:
        while True:
            response = await client.get(f"{base_url}/models", params=params)
            await _ensure_success(response, redact_errors=True)
            data = parse_provider_object(response.content)
            entries = data.get("data")
            if not isinstance(entries, list):
                raise _invalid_response()
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
                    raise _invalid_response()
                if not official or entry.get("lifecycle", "active") == "active":
                    models.append(_model(entry, official=official))
            if not data.get("has_more"):
                return models
            cursor = data.get("last_id")
            if not isinstance(cursor, str) or not cursor or cursor in cursors or len(cursors) >= 10:
                raise _invalid_response()
            cursors.add(cursor)
            params["after_id"] = cursor


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _compatible(request: ProviderRequest) -> bool:
    return request.continuation_scope.get("adapterType") == "openai-compatible"


def _thinking_block(block: dict[str, Any], compatible: bool) -> dict[str, Any] | None:
    if block.get("type") == "thinking" and isinstance(block.get("thinking"), str):
        if compatible:
            # Compatible servers can omit the signature and include their own opaque fields.
            return {key: block[key] for key in sorted(block)}
        if block.get("signature"):
            return {key: block[key] for key in ("type", "thinking", "signature")}
    if block.get("type") == "redacted_thinking" and block.get("data"):
        return {key: block[key] for key in ("type", "data")}
    return None


def _wire(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def _assistant_blocks(message: dict[str, Any], scope: dict, prefix: str | None) -> list[dict[str, Any]]:
    text = message.get("content") or ""
    calls = {
        call["id"]: {"type": "tool_use", "id": call["id"], "name": call["name"],
                     "input": json.loads(tool_arguments_json(call))}
        for call in message.get("tool_calls") or []
    }
    replay = _object(replay_data(message, scope).get(REPLAY_KEY))
    layout = replay.get("layout")
    if isinstance(layout, list) and (
        sum(part for part in layout if type(part) is int) == len(text)
        and [part for part in layout if isinstance(part, str)] == list(calls)
    ):
        blocks = []
        offset = 0
        for part in layout:
            if type(part) is int and part > 0:
                blocks.append(_text(text[offset:offset + part]))
                offset += part
            elif isinstance(part, str):
                blocks.append(calls[part])
            elif prefix is not None and replay.get("prefix") == prefix:
                if block := _thinking_block(_object(part), scope.get("adapterType") == "openai-compatible"):
                    blocks.append(block)
        return blocks
    return ([_text(text)] if text else []) + list(calls.values())


def messages_body(request: ProviderRequest, *, input_prefix: list[str] | None = None) -> dict[str, Any]:
    compatible = _compatible(request)
    minimax = compatible and request.continuation_scope.get("endpoint") in MINIMAX_URLS
    replay_thinking = request.enable_thinking is True or (compatible and request.enable_thinking is None)
    messages: list[dict[str, Any]] = []
    system: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    media = _media_by_message(request.media)
    leading = True
    tools = [{"name": tool["name"], "description": tool.get("description", ""),
              "input_schema": tool["parameters"]} for tool in request.tools]
    if minimax and request.tool_choice == "none":
        tools = []
    digest = hashlib.sha256()
    hashed = 0
    prefix_started = False

    def prefix() -> str:
        nonlocal hashed, prefix_started
        if not prefix_started:
            digest.update(_wire([tools, system]))
            prefix_started = True
        # A same-role append may still extend the last wire message.
        for item in messages[hashed:-1]:
            digest.update(_wire(item))
        hashed = len(messages) - 1
        snapshot = digest.copy()
        snapshot.update(_wire(messages[-1]))
        return snapshot.hexdigest()

    def append(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": list(blocks)})

    def flush_notices(next_role: str | None) -> None:
        if not notices:
            return
        if (not compatible and request.anthropic_system_updates and next_role in {None, "assistant"}
                and messages and messages[-1]["role"] == "user"):
            append("system", notices)
        else:
            append("user", [_text(f'[Host context]\n{block["text"]}') for block in notices])
        notices.clear()

    for index, message in enumerate(request.messages):
        role = message["role"]
        text = message.get("content") or ""
        if role == "system":
            if text:
                (system if leading else notices).append(_text(text))
            continue
        leading = False
        attachments = []
        for item in media.get(index, []):
            if item.data_url and (item.modality == "image" or (minimax and item.modality == "video")):
                if item.modality == "video" and item.mime_type not in {"video/mp4", "video/quicktime"}:
                    raise ProviderError("Unsupported video format", code="provider.modelCapabilityUnavailable")
                _, _, encoded = item.data_url.partition(",")
                kind = item.modality
            elif not minimax and item.modality == "pdf" and item.data_base64:
                encoded = item.data_base64
                kind = "document"
            else:
                attachments.append(_text(_media_marker(item)))
                continue
            attachments.append({
                "type": kind,
                "source": {"type": "base64", "media_type": item.mime_type, "data": encoded},
            })
        if role == "tool":
            result = {"type": "tool_result", "tool_use_id": message.get("tool_call_id")}
            if attachments:
                result["content"] = ([_text(text)] if text else []) + attachments
            elif text:
                result["content"] = text
            append("user", [result])
        else:
            # Never put notices between tool_use and returns, or ahead of parallel results.
            flush_notices(role)
            if role == "assistant":
                # Claude binds signed thinking to the input that preceded it. A changed
                # tool offer, permission-filtered history, or compaction invalidates it.
                saved_prefix = prefix() if messages and messages[-1]["role"] != "assistant" and replay_thinking else None
                append(role, _assistant_blocks(message, request.continuation_scope, saved_prefix))
                append("user", attachments)
            else:
                append(role, ([_text(text)] if text else []) + attachments)
    flush_notices(None)
    if input_prefix is not None and messages and replay_thinking:
        input_prefix.append(prefix())

    if not compatible:
        cache = {"type": "ephemeral"}
        if tools:
            tools[-1]["cache_control"] = cache
        if system:
            system[-1]["cache_control"] = cache
        for message in reversed(messages):
            tail = next((block for block in reversed(message["content"])
                         if block["type"] not in {"thinking", "redacted_thinking"}), None)
            if tail is not None:
                tail["cache_control"] = cache
                break

    body: dict[str, Any] = {"model": request.model}
    # Local estimation precedes allocation; only dispatch knows the actual remaining budget.
    if request.max_output_tokens is not None or not compatible:
        body["max_tokens"] = request.max_output_tokens or DEFAULT_MAX_TOKENS
    body.update(messages=messages, stream=request.stream)
    if system:
        body["system"] = system
    if tools:
        body["tools"] = tools
        choice = {"auto": "auto", "required": "any", "none": "none"}[request.tool_choice]
        if minimax or (not compatible and choice == "any" and _NO_FORCED_TOOLS.match(request.model)):
            choice = "auto"
        body["tool_choice"] = {"type": choice}
        if not minimax and request.tool_choice != "none" and not request.supports_parallel_tool_calls:
            body["tool_choice"]["disable_parallel_tool_use"] = True
    if request.enable_thinking is False:
        body["thinking"] = {"type": "disabled"}
    elif request.enable_thinking:
        body["thinking"] = {"type": "adaptive"}
        if not compatible:
            body["thinking"]["display"] = "summarized"
        if request.reasoning_effort is not None:
            body["output_config"] = {"effort": request.reasoning_effort.value}
    return body


def _usage(value: dict[str, Any]) -> dict[str, int]:
    counts = {}
    for source, target in (("cache_read_input_tokens", "cached_input_tokens"),
                           ("cache_creation_input_tokens", "cache_write_input_tokens"),
                           ("output_tokens", "output_tokens")):
        if type(tokens := value.get(source)) is int and tokens >= 0:
            counts[target] = tokens
    if type(raw_input := value.get("input_tokens")) is int and raw_input >= 0:
        counts["input_tokens"] = raw_input + counts.get("cached_input_tokens", 0) + counts.get("cache_write_input_tokens", 0)
        if "output_tokens" in counts:
            counts["total_tokens"] = counts["input_tokens"] + counts["output_tokens"]
    if type(tokens := _object(value.get("output_tokens_details")).get("thinking_tokens")) is int and tokens >= 0:
        counts["reasoning_tokens"] = tokens
    return counts


def _invalid_response() -> ProviderError:
    return ProviderError("Invalid Anthropic response", code="provider.invalidResponse")


def _result(data: dict[str, Any], *, compatible: bool = False) -> ProviderResult:
    blocks = data.get("content")
    if not isinstance(blocks, list) or not all(isinstance(block, dict) and isinstance(block.get("type"), str) for block in blocks):
        raise _invalid_response()
    result = ProviderResult(usage=_usage(_object(data.get("usage"))),
                            finish_reason=_normalize_finish_reason(data.get("stop_reason")))
    layout = []
    text_parts = []
    thinking_parts = []
    for block in blocks:
        if block.get("type") == "text" and isinstance(text := block.get("text"), str):
            text_parts.append(text)
            layout.append(len(text))
        elif block.get("type") == "tool_use":
            call = parse_tool_call(block.get("id"), block.get("name"), block.get("input"))
            result.tool_calls.append(call)
            layout.append(call.id)
        elif (thinking := _thinking_block(block, compatible)) is not None:
            layout.append(thinking)
            if thinking.get("thinking"):
                thinking_parts.append(thinking["thinking"])
    if result.finish_reason != "length" and bool(result.tool_calls) != (result.finish_reason == "tool_use"):
        raise _invalid_response()
    result.content = "".join(text_parts)
    result.reasoning = _public_reasoning("\n\n".join(thinking_parts), kind="content" if compatible else "summary", usage=result.usage)
    if layout:
        result.provider_data[REPLAY_KEY] = {"layout": layout}
    return result.validate_tool_calls()


async def _stream_result(
    events: AsyncIterator[dict[str, Any]], request: ProviderRequest,
    on_delta: DeltaCallback | None, on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderResult:
    blocks: dict[int, dict[str, Any]] = {}
    fragments: dict[tuple[int, str], list[str]] = {}
    open_blocks: set[int] = set()
    usage: dict[str, Any] = {}
    stop_reason = None
    started = False
    reasoning_kind = "content" if _compatible(request) else "summary"
    for_tool_signal = request.on_tool_signal
    async for event in events:
        kind = event.get("type")
        index = event.get("index")
        if kind == "message_start":
            message = _object(event.get("message"))
            if started or message.get("stop_reason") is not None or message.get("content"):
                raise _invalid_response()
            started = True
            if request.transport_diagnostic is not None:
                request.transport_diagnostic["responseStarted"] = True
            usage.update(_object(message.get("usage")))
        elif kind == "content_block_start":
            if not started or stop_reason is not None or type(index) is not int or index < 0 or index in blocks:
                raise _invalid_response()
            block = blocks[index] = dict(_object(event.get("content_block")))
            open_blocks.add(index)
            if block.get("type") == "tool_use" and for_tool_signal is not None:
                for_tool_signal()
                for_tool_signal = None
            if on_delta and block.get("type") == "text" and block.get("text"):
                await on_delta(block["text"])
            if on_reasoning and block.get("type") == "thinking" and block.get("thinking"):
                await on_reasoning(block["thinking"], reasoning_kind)
        elif kind == "content_block_delta":
            if type(index) is not int or index not in open_blocks:
                raise _invalid_response()
            delta = _object(event.get("delta"))
            delta_type = delta.get("type")
            if not isinstance(delta_type, str):
                raise _invalid_response()
            target = {"text_delta": ("text", "text"), "input_json_delta": ("tool_use", "partial_json"),
                      "thinking_delta": ("thinking", "thinking"), "signature_delta": ("thinking", "signature")}.get(delta_type)
            if target:
                block_type, field = target
                value = delta.get(field)
                if not isinstance(value, str) or blocks[index].get("type") != block_type:
                    raise _invalid_response()
                fragments.setdefault((index, field), []).append(value)
                if field == "text" and on_delta and value:
                    await on_delta(value)
                if field == "thinking" and on_reasoning and value:
                    await on_reasoning(value, reasoning_kind)
        elif kind == "content_block_stop":
            if type(index) is not int or index not in open_blocks:
                raise _invalid_response()
            open_blocks.remove(index)
            for field in ("text", "thinking", "signature", "partial_json"):
                if parts := fragments.pop((index, field), None):
                    block = blocks[index]
                    if field == "partial_json":
                        # The native stream starts with an empty object. A populated
                        # start is independent evidence, not a prefix to overwrite.
                        arguments = "".join(parts)
                        initial = block.get("input")
                        if initial not in (None, {}) and not same_tool_arguments(initial, arguments):
                            raise _invalid_response()
                        block["input"] = arguments
                    else:
                        block[field] = ("" if field == "signature" else block.get(field, "")) + "".join(parts)
        elif kind == "message_delta":
            if not started or open_blocks:
                raise _invalid_response()
            reason = _object(event.get("delta")).get("stop_reason")
            if reason is not None:
                if not isinstance(reason, str) or not reason or stop_reason not in (None, reason):
                    raise _invalid_response()
                stop_reason = reason
            usage.update({key: value for key, value in _object(event.get("usage")).items() if value is not None})
        elif kind == "message_stop":
            if not started or open_blocks or not stop_reason or max(blocks, default=-1) >= len(blocks):
                raise _invalid_response()
            return _result({"content": [blocks[i] for i in range(len(blocks))], "usage": usage, "stop_reason": stop_reason},
                           compatible=_compatible(request))
    raise ProviderError("Anthropic stream ended before completion", code="provider.connectionInterrupted")


async def operation(
    _runtime: AdapterRuntime, _db: AsyncSession, _provider: LlmProviderConfig, _credential: Any | None,
    api_key: str | None, _api_type: ApiType, request: ProviderRequest, on_delta: DeltaCallback | None,
    on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderOperation:
    return messages_operation(BASE_URL, _headers(api_key), request, on_delta, on_reasoning)


def messages_operation(
    base_url: str, headers: dict[str, str], request: ProviderRequest,
    on_delta: DeltaCallback | None, on_reasoning: ReasoningDeltaCallback | None,
) -> ProviderOperation:
    compatible = _compatible(request)
    expected = request.continuation_scope.get("endpoint") if compatible else BASE_URL
    if expected != base_url:
        raise ProviderError("Mismatched Messages endpoint", code="provider.configurationInvalid")
    if compatible and not request.max_output_tokens:
        raise ProviderError("Missing Messages output budget", code="provider.configurationInvalid")

    async def execute() -> ProviderResult:
        input_prefix: list[str] = []
        body = await asyncio.to_thread(messages_body, request, input_prefix=input_prefix)
        if request.observe_body:
            await request.observe_body(body)
        diagnostic = request.begin_http_diagnostic()
        async with httpx.AsyncClient(timeout=request.timeout, headers=headers, follow_redirects=False) as client:
            url = f"{base_url}/messages"
            if request.media:
                client.event_hooks["request"].append(_check_media_request_size)
            if request.stream:
                async with client.stream("POST", url, json=body) as response:
                    await _ensure_success(response, redact_errors=True, diagnostic=diagnostic)
                    result = await _stream_result(
                        _sse_events(response, redact_errors=True, diagnostic=diagnostic),
                        request, on_delta, on_reasoning,
                    )
            else:
                response = await client.post(url, json=body)
                await _ensure_success(response, redact_errors=True, diagnostic=diagnostic)
                result = _result(parse_provider_object(response.content), compatible=compatible)
                if result.reasoning and on_reasoning:
                    await on_reasoning(result.reasoning.text, result.reasoning.kind)
                if result.content and on_delta:
                    await on_delta(result.content)
        if request.tools and request.tool_choice == "required" and not result.tool_calls:
            raise ProviderError("Anthropic did not return a required tool call", code="provider.invalidResponse")
        if compatible and result.tool_calls and (not request.tools or request.tool_choice == "none"):
            raise _invalid_response()
        if input_prefix and REPLAY_KEY in result.provider_data:
            result.provider_data[REPLAY_KEY]["prefix"] = input_prefix[0]
        return result

    return execute

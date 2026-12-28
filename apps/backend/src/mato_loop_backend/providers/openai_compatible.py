from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from io import StringIO
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from mato_loop_backend import __version__
from mato_loop_backend.providers.base import (
    DeltaCallback,
    ProviderError,
    ProviderMedia,
    ProviderRequest,
    ProviderResult,
    PublicReasoning,
    ReasoningDeltaCallback,
    ReportedUsageReader,
    ToolCall,
    parse_provider_object,
    parse_tool_arguments,
    parse_tool_call,
    reasoning_items,
    replay_data,
    same_tool_arguments,
    tool_arguments_json,
    unique_fields,
)
from mato_loop_backend.providers.minimax.models import OPENAI_BASE_URL as MINIMAX_BASE_URL
from mato_loop_backend.providers.reasoning import (
    TaggedReasoningStream,
    split_tagged_reasoning,
)
from mato_loop_backend.settings.models import (
    ModelCapability,
    ModelInputModality,
    ReasoningEffort,
)

logger = logging.getLogger(__name__)

_PROVIDER_REQUEST_ID_HEADERS = (
    "x-request-id",
    "request-id",
    "x-correlation-id",
    "trace-id",
)
_DATA_URL = re.compile(r"data:[^\s,;]+(?:;[^\s,]+)*,[^\s]+", re.IGNORECASE)
_BEARER_TOKEN = re.compile(r"\bBearer\s+\S+", re.IGNORECASE)
_SENSITIVE_PROVIDER_TEXT = re.compile(
    r"\b(?:api[-_ ]?key|authorization|password|secret|access[-_ ]?token|refresh[-_ ]?token)\b",
    re.IGNORECASE,
)
_URL_QUERY = re.compile(r"(https?://[^\s?#]+)\?[^\s#]+", re.IGNORECASE)
_MAX_MULTILINE_SSE_EVENT_CHARS = 8 * 1024 * 1024
_MEDIA_REQUEST_BYTES = {"api.anthropic.com": 128_000_000, "api.openai.com": 512_000_000}


async def _check_media_request_size(request: httpx.Request) -> None:
    # Check the final JSON including base64 once. Do not infer proxy or Codex limits from the public APIs.
    limit = _MEDIA_REQUEST_BYTES.get(request.url.host)
    if limit is not None and len(request.content) > limit:
        raise ProviderError("Media request exceeds provider limit", code="provider.responseTooLarge")


def _reasoning_metadata(value: dict[str, Any], flags: dict, defaults: dict) -> dict[str, Any]:
    # A thinking switch alone does not advertise any particular effort levels.
    keys = ("reasoning_efforts", "supported_reasoning_efforts", "supported_reasoning_levels",
            "reasoning_levels", "reasoning_effort")
    default = value.get("default_reasoning_effort") or value.get("default_reasoning_level")
    default = default or flags.get("default_reasoning_effort") or defaults.get("reasoning_effort")
    candidates = [(source.get(key), default) for source in (value, flags) for key in keys]
    effort = value.get("effort")
    if isinstance(effort, dict):
        candidates.append((effort.get("supported_levels"), effort.get("default_level")))
    for raw, default_level in candidates:
        if not isinstance(raw, list):
            continue
        levels = [item.get("effort") if isinstance(item, dict) else item for item in raw]
        efforts = list(dict.fromkeys(level for level in levels if isinstance(level, str) and level in ReasoningEffort))
        if efforts:
            return {
                "reasoning_efforts": efforts,
                "default_reasoning_effort": default_level if default_level in efforts else None,
            }
    return {"reasoning_efforts": None, "default_reasoning_effort": None}


class DiscoveredModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1)
    capabilities: set[ModelCapability] = Field(
        default_factory=lambda: {ModelCapability.CHAT}
    )
    input_modalities: set[ModelInputModality] | None = None
    default_reasoning_effort: ReasoningEffort | None = None
    reasoning_efforts: list[ReasoningEffort] | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_modalities(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        flags = value.get("capabilities")
        flags = flags if isinstance(flags, dict) else {}
        defaults = value.get("sampling_defaults")
        defaults = defaults if isinstance(defaults, dict) else {}
        parameters = value.get("supported_parameters")
        parameters = parameters if isinstance(parameters, list) else []
        value = {**value, **_reasoning_metadata(value, flags, defaults)}
        for field, names in (
            ("supports_image_input", ("vision",)),
            ("supports_tools", ("tools", "function_calling", "tool_calling")),
            ("supports_parallel_tool_calls", ("parallel_tool_calls",)),
            ("supports_reasoning", ("reasoning", "reasoning_effort")),
        ):
            if isinstance(value.get(field), bool):
                continue
            flag = next((flags[k] for k in (field, *names) if isinstance(flags.get(k), bool)), None)
            if flag is not None:
                value[field] = flag
            elif any(key in parameters for key in names):
                value[field] = True
        if defaults.get("enable_thinking") is True:
            value.setdefault("supports_reasoning", True)
        architecture = value.get("architecture")
        if not isinstance(architecture, dict):
            architecture = {}
        if value.get("input_modalities") is None and isinstance(architecture.get("input_modalities"), list):
            value = {**value, "input_modalities": architecture["input_modalities"]}
        outputs = value.get("output_modalities", architecture.get("output_modalities"))
        # Some servers only report feature flags, not the model's task type.
        chat_features = value["reasoning_efforts"] or value.get("supports_reasoning") is True or value.get("supports_tools") is True
        if (flags and not cls.normalize_capabilities(flags)
                and not any(k in flags for k in ("chat", "chat_completion"))
                and value.get("capabilities_authoritative") is not True
                and (outputs == ["text"] or outputs is None and chat_features)):
            value["capabilities"] = {ModelCapability.CHAT}
        if value.get("capabilities") is None:
            if outputs == ["decisions"]:
                return {**value, "capabilities": {ModelCapability.DECISION}}
            if (outputs == ["audio"] and value.get("input_modalities") == ["text"]) or (
                outputs is None and isinstance(value.get("speech_voices"), list) and value["speech_voices"]
            ):
                return {**value, "capabilities": {ModelCapability.SPEECH_GENERATION}}
        return value

    @field_validator("capabilities", mode="before")
    @classmethod
    def normalize_capabilities(cls, value: Any) -> Any:
        if isinstance(value, dict):
            value = [key for key, enabled in value.items() if enabled is True]
        if isinstance(value, (list, set, tuple)):
            aliases = {
                "chat_completion": ModelCapability.CHAT,
                "function_calling": ModelCapability.CHAT,
                "systemone": ModelCapability.DECISION,
                "image_to_image": ModelCapability.IMAGE_EDITING,
                "text_to_speech": ModelCapability.SPEECH_GENERATION,
                "tts": ModelCapability.SPEECH_GENERATION,
            }
            known = {item.value for item in ModelCapability}
            capabilities = {
                aliases.get(item, item) for item in value
                if isinstance(item, str) and (item in known or item in aliases)
            }
            return {ModelCapability.DECISION} if ModelCapability.DECISION in capabilities else capabilities
        return value

    @property
    def discovered_max_output_tokens(self) -> int | None:
        # OpenRouter /models documents this as an output cap, not a generation default.
        top_provider = (self.__pydantic_extra__ or {}).get("top_provider")
        value = top_provider.get("max_completion_tokens") if isinstance(top_provider, dict) else None
        return value if type(value) is int and value > 0 else None

    @model_validator(mode="after")
    def derive_legacy_image_capability(self) -> DiscoveredModel:
        if self.input_modalities is not None:
            self.__pydantic_extra__ = self.__pydantic_extra__ or {}
            self.__pydantic_extra__["supports_image_input"] = (
                ModelInputModality.IMAGE in self.input_modalities
            )
        return self

    @property
    def metadata(self) -> dict[str, Any]:
        allowed = {
            "name",
            "object",
            "created",
            "owned_by",
            "root",
            "parent",
            "context_length",
            "max_model_len",
            "max_context_window",
            "context_window",
            "recipe",
            "supports_image_input",
            "supports_reasoning",
            "input_modalities",
            "supports_tools",
            "supports_parallel_tool_calls",
            "capabilities_authoritative",
            "native_for_chat_provider",
            "default_reasoning_effort",
            "reasoning_efforts",
            "api_model_id",
            "copilot_api_type",
            "copilot_websocket",
            "copilot_max_prompt_tokens",
            "copilot_max_output_tokens",
            "anthropic_max_output_tokens",
            "anthropic_adaptive_thinking",
            "anthropic_disable_thinking",
            "service_tier",
            "supports_reasoning_effort_updates",
            "default_speech_voice",
        }
        metadata: dict[str, Any] = {}
        for key, value in self.model_dump(
            exclude={"id", "capabilities"}, exclude_none=True
        ).items():
            if key == "input_modalities" and isinstance(value, set):
                metadata[key] = sorted(str(item) for item in value)
                continue
            if key == "reasoning_efforts" and isinstance(value, list):
                metadata[key] = [str(item) for item in value]
                continue
            if key not in allowed or not isinstance(value, (str, int, float, bool, type(None))):
                continue
            metadata[key] = value[:500] if isinstance(value, str) else value
        labels = self.__pydantic_extra__.get("labels") if self.__pydantic_extra__ else None
        if isinstance(labels, list):
            metadata["labels"] = [
                item[:100] for item in labels[:64] if isinstance(item, str)
            ]
        image_defaults = (
            self.__pydantic_extra__.get("image_defaults") if self.__pydantic_extra__ else None
        )
        if isinstance(image_defaults, dict):
            metadata["image_defaults"] = {
                key[:100]: value[:500] if isinstance(value, str) else value
                for key, value in list(image_defaults.items())[:32]
                if isinstance(key, str)
                and isinstance(value, (str, int, float, bool, type(None)))
            }
        voices = (self.__pydantic_extra__ or {}).get("speech_voices")
        if isinstance(voices, list) and voices:
            names = {voice.strip() for voice in voices[:5000]
                     if isinstance(voice, str) and 0 < len(voice.strip()) <= 500}
            if names:
                metadata["speech_voices"] = sorted(names)
        if self.discovered_max_output_tokens is not None:
            metadata["top_provider"] = {
                "max_completion_tokens": self.discovered_max_output_tokens
            }
        return metadata


class _ModelListResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    data: list[DiscoveredModel]


async def _sse_events(
    response: httpx.Response, *, redact_errors: bool = False, typed: bool = True,
    diagnostic: dict | None = None, done_event: dict | None = None,
) -> AsyncIterator[dict[str, Any]]:
    first: str | None = None
    buffer: StringIO | None = None
    async for line in response.aiter_lines():
        if line:
            if line.startswith("data:"):
                value = line[5:]
            elif line == "data":
                value = ""
            else:
                continue
            if first is None:
                first = value
            else:
                # Only multiline events need a buffer. Bound it even without an event delimiter.
                size = len(first) if buffer is None else buffer.tell()
                if size + len(value) + 1 > _MAX_MULTILINE_SSE_EVENT_CHARS:
                    raise ProviderError(
                        "Provider stream event is too large", code="provider.responseTooLarge"
                    )
                if buffer is None:
                    buffer = StringIO()
                    buffer.write(first)
                buffer.write("\n")
                buffer.write(value)
            continue
        if first is None:
            continue
        data = (first if buffer is None else buffer.getvalue()).strip()
        first = buffer = None
        if data == "[DONE]":
            if done_event is not None:
                yield done_event
            return
        if not data:
            continue
        if diagnostic is not None:
            diagnostic["receivedEvent"] = True
        event = parse_provider_object(data)
        if event.get("error") is not None or event.get("type") == "error":
            raise _failed_response_error(
                event if "error" in event else {"error": event}, redact_errors=redact_errors
            )
        if typed and (not isinstance(event.get("type"), str) or not event["type"]):
            raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
        yield event
    if first is not None:
        raise ProviderError("Truncated provider stream event", code="provider.connectionInterrupted")


def _tools_payload(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "function": tool} for tool in tools]


def _media_by_message(media: list[ProviderMedia]) -> dict[int, list[ProviderMedia]]:
    grouped: dict[int, list[ProviderMedia]] = {}
    for item in media:
        grouped.setdefault(item.message_index, []).append(item)
    return grouped


def _media_marker(item: ProviderMedia) -> str:
    label = "PDF" if item.modality == "pdf" else item.modality.capitalize()
    if item.status == "unsupported":
        return f"[{label} attachment not sent to this model]"
    return f"[{label} attachment unavailable]"


def _media_context_marker(source_role: str, media: list[ProviderMedia]) -> str:
    if source_role == "tool":
        return (
            "[Tool-result media for internal inspection. It belongs to the preceding tool "
            "result and is not a new user message or upload. Inspect it and correct the result "
            "if needed before replying.]"
        )
    return "[Session image]" if all(item.modality == "image" for item in media) else "[Session media]"


def _file_part(item: ProviderMedia) -> dict[str, str]:
    return {
        "filename": f"document.{item.format}",
        "file_data": f"data:{item.mime_type};base64,{item.data_base64}",
    }


def _chat_media_message(
    media: list[ProviderMedia], *, source_role: str
) -> dict[str, Any]:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": _media_context_marker(source_role, media)}
    ]
    for item in media:
        if item.modality == "video" and item.data_url:
            content.append({"type": "video_url", "video_url": {"url": item.data_url}})
        elif item.modality == "pdf" and item.data_base64:
            content.append({"type": "file", "file": _file_part(item)})
        elif item.modality == "audio" and item.data_base64 and item.format:
            content.append(
                {
                    "type": "input_audio",
                    "input_audio": {"data": item.data_base64, "format": item.format},
                }
            )
        elif item.modality == "image" and item.data_url:
            content.append({"type": "image_url", "image_url": {"url": item.data_url}})
        else:
            content.append({"type": "text", "text": _media_marker(item)})
    return {"role": "user", "content": content}


def _chat_messages(
    messages: list[dict[str, Any]],
    continuation_scope: dict[str, str | None] | None = None,
    media: list[ProviderMedia] | None = None,
) -> list[dict[str, Any]]:
    converted = []
    leading_system = True
    grouped_media = _media_by_message(media or [])
    pending_tool_media: list[list[ProviderMedia]] = []
    for index, message in enumerate(messages):
        item = {"role": message["role"], "content": message.get("content") or ""}
        if message.get("tool_call_id"):
            item["tool_call_id"] = message["tool_call_id"]
        if message.get("tool_calls"):
            item["tool_calls"] = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": tool_arguments_json(call),
                    },
                }
                for call in message["tool_calls"]
            ]
        saved = replay_data(message, continuation_scope)
        if isinstance(details := saved.get("chat_reasoning_details"), list):
            item["reasoning_details"] = _ordered_replay(details)
        if isinstance(reasoning := saved.get("chat_reasoning_content"), str):
            item["reasoning_content"] = reasoning
        if leading_system and item["role"] == "system" and converted:
            converted[0]["content"] += "\n\n" + item["content"]
        else:
            converted.append(item)
        leading_system = leading_system and item["role"] == "system"
        message_media = grouped_media.get(index)
        if message["role"] == "tool":
            if message_media:
                pending_tool_media.append(message_media)
            next_is_tool = index + 1 < len(messages) and messages[index + 1]["role"] == "tool"
            if not next_is_tool:
                converted.extend(
                    _chat_media_message(items, source_role="tool")
                    for items in pending_tool_media
                )
                pending_tool_media.clear()
        elif message_media:
            converted.append(
                _chat_media_message(message_media, source_role=message["role"])
            )
    return converted


def _direct_thinking_options(base_url: str) -> bool:
    hostname = (urlparse(base_url).hostname or "").casefold()
    return hostname.startswith("dashscope") and hostname.endswith(".aliyuncs.com")


def _chat_body(
    request: ProviderRequest, *, direct_thinking_options: bool = False
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model,
        "messages": _chat_messages(request.messages, request.continuation_scope, request.media),
        "stream": request.stream,
    }
    if request.stream and request.include_usage:
        body["stream_options"] = {"include_usage": True}
    if request.prompt_cache_key:
        body["prompt_cache_key"] = request.prompt_cache_key
    if request.max_output_tokens is not None:
        body["max_tokens"] = request.max_output_tokens
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.reasoning_effort is not None:
        body["reasoning_effort"] = request.reasoning_effort.value
    if request.enable_thinking is not None:
        if direct_thinking_options:
            body["enable_thinking"] = request.enable_thinking
        else:
            body["chat_template_kwargs"] = {
                "enable_thinking": request.enable_thinking
            }
    if request.tools:
        body["tools"] = _tools_payload(request.tools)
        body["tool_choice"] = request.tool_choice
        if request.supports_parallel_tool_calls:
            body["parallel_tool_calls"] = True
    return body


def _ordered_replay(value: Any) -> Any:
    # JSONB can reorder object keys at any depth. Preserve arrays and opaque strings verbatim.
    if isinstance(value, dict):
        return {key: _ordered_replay(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_ordered_replay(item) for item in value]
    return value


def _layout_digest(layout: list, text: str, call_ids: list[str]) -> str:
    # Bind boundaries to the original wire text and ordered calls, not just their lengths.
    wire = json.dumps([layout, text, call_ids], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(wire.encode()).hexdigest()


def _responses_phase(items: list[dict], text: str, calls: list[ToolCall]) -> str | dict | None:
    layout = []
    parts = []
    ids = []
    phase = None
    for item in items:
        if item.get("role") == "assistant":
            blocks = [part["text"] for part in item["content"]]
            if not all(isinstance(block, str) and block for block in blocks):
                return None
            parts.extend(blocks)
            phase = item.get("phase")
            layout.append({"phase": phase, "lengths": [len(block) for block in blocks]})
        else:
            layout.append(item["type"])
            if item["type"] == "function_call":
                ids.append(item["call_id"])
    if ("".join(parts) != text or ids != [call.id for call in calls]
            or not all(ids) or len(set(ids)) != len(ids)):
        return None
    # Leading reasoning, an optional single text block and trailing calls need no layout.
    normal = ["reasoning"] * layout.count("reasoning")
    if text:
        normal.append({"phase": phase, "lengths": [len(text)]})
    if layout == normal + ["function_call"] * len(ids) and phase in (None, "commentary" if calls else "final_answer"):
        return phase
    return {"layout": layout, "digest": _layout_digest(layout, text, ids)}


def _responses_replay_data(items: list[dict], text: str, calls: list[ToolCall]) -> dict[str, Any]:
    # Never retain another copy of visible text or arguments. Both are rebuilt
    # from the current authorized projection regardless of transport.
    data: dict[str, Any] = {}
    reasoning = [item for item in items if item.get("type") == "reasoning"]
    if reasoning:
        data["responses_output_items"] = reasoning
    if phase := _responses_phase(items, text, calls):
        data["responses_phase"] = phase
    return data


def _replay_layout(saved: dict, text: str, calls: list[dict], reasoning: list[dict]) -> list[dict] | None:
    layout = saved.get("layout")
    if not isinstance(layout, list) or saved.get("digest") != _layout_digest(
        layout, text, [call["call_id"] for call in calls],
    ):
        return None
    if layout.count("function_call") != len(calls) or layout.count("reasoning") != len(reasoning):
        return None
    pending_calls, pending_reasoning = iter(calls), iter(reasoning)
    result = []
    offset = 0
    for slot in layout:
        if slot == "reasoning":
            result.append(next(pending_reasoning))
        elif slot == "function_call":
            result.append(next(pending_calls))
        elif isinstance(slot, dict) and slot.get("phase") in (None, "commentary", "final_answer"):
            lengths = slot.get("lengths")
            if not isinstance(lengths, list) or not lengths:
                return None
            blocks = []
            for size in lengths:
                if type(size) is not int or not 0 < size <= len(text) - offset:
                    return None
                blocks.append({"type": "output_text", "text": text[offset:offset + size]})
                offset += size
            message = {"role": "assistant", "content": blocks}
            if slot.get("phase"):
                message["phase"] = slot["phase"]
            result.append(message)
        else:
            return None
    return result if offset == len(text) else None


def _responses_input(
    messages: list[dict[str, Any]],
    continuation_scope: dict[str, str | None] | None = None,
    media: list[ProviderMedia] | None = None,
    *,
    reasoning_token_estimates: dict[int, int] | None = None,
    configuration_updates: dict[int, tuple[str, ...]] | None = None,
    omit_reasoning: bool = False,
) -> list[dict[str, Any]]:
    allowed_media = {"image"}
    if (continuation_scope or {}).get("adapterType") == "openai-codex":
        allowed_media.add("audio")
    elif (continuation_scope or {}).get("adapterType") == "openai-compatible":
        allowed_media.update(("pdf", "office"))
    if any(item.modality not in allowed_media for item in media or []):
        raise ProviderError(
            "Responses API transport does not support the native media input",
            code="provider.modelCapabilityUnavailable",
        )
    items: list[dict[str, Any]] = []
    if reasoning_token_estimates is not None:
        reasoning_token_estimates.clear()
    grouped_media = _media_by_message(media or [])
    pending_tool_media: list[list[ProviderMedia]] = []

    def append_media(values: list[ProviderMedia], *, source_role: str) -> None:
        content: list[dict[str, Any]] = [
            {"type": "input_text", "text": _media_context_marker(source_role, values)}
        ]
        for item in values:
            if item.modality == "audio" and item.data_base64:
                content.append({
                    "type": "input_audio",
                    "audio_url": f"data:{item.mime_type};base64,{item.data_base64}",
                })
            elif item.modality in {"pdf", "office"} and item.data_base64:
                content.append({"type": "input_file", **_file_part(item)})
            elif item.modality == "image" and item.data_url:
                content.append({"type": "input_image", "image_url": item.data_url})
            else:
                content.append({"type": "input_text", "text": _media_marker(item)})
        items.append({"role": "user", "content": content})

    def append_configuration(position: int) -> None:
        for effort in (configuration_updates or {}).get(position, ()):
            items.append({"type": "configuration_update", "reasoning": {"effort": effort}})

    for index, message in enumerate(messages):
        append_configuration(index)
        first_item = len(items)
        role = message["role"]
        content = message.get("content") or ""
        has_tool_calls = bool(message.get("tool_calls"))
        provider_data = message.get("provider_data") or {}
        if role == "system":
            if content:
                items.append({"role": "developer", "content": content})
        elif role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("tool_call_id"),
                    "output": content,
                }
            )
        else:
            saved_data = replay_data(message, continuation_scope)
            saved_phase = saved_data.get("responses_phase")
            replayed_reasoning = [] if omit_reasoning else reasoning_items(saved_data.get("responses_output_items"))
            calls = [
                {"type": "function_call", "call_id": call["id"], "name": call["name"],
                 "arguments": tool_arguments_json(call)}
                for call in message.get("tool_calls") or []
            ]
            has_layout = isinstance(saved_phase, dict) and "layout" in saved_phase
            ordered = _replay_layout(saved_phase, content, calls, replayed_reasoning) if has_layout else None
            if ordered is not None:
                items.extend(ordered)
            else:
                items.extend(replayed_reasoning)
                content_type = "output_text" if role == "assistant" else "input_text"
                if content:
                    item = {"role": role, "content": [{"type": content_type, "text": content}]}
                    if role == "assistant":
                        phase = "commentary" if has_tool_calls else "final_answer"
                        if saved_phase == phase:
                            item["phase"] = phase
                    items.append(item)
                items.extend(calls)
        if reasoning_token_estimates is not None and role == "assistant":
            usage = provider_data.get("usage")
            if isinstance(usage, dict):
                tokens = usage.get("reasoning_tokens")
                output_tokens = usage.get("output_tokens")
                if (
                    type(tokens) is int and type(output_tokens) is int
                    and 0 <= tokens <= output_tokens
                ):
                    opaque_indices = [
                        position for position in range(first_item, len(items))
                        if items[position].get("type") == "reasoning"
                        and items[position].get("encrypted_content")
                    ]
                    if opaque_indices:
                        # Usage belongs to the source response, not each replay item. Allow
                        # extra opaque framing; this remains an estimate, not a token bound.
                        reserve = (tokens + 256 + len(opaque_indices) - 1) // len(opaque_indices)
                        reasoning_token_estimates.update(
                            (position, reserve) for position in opaque_indices
                        )
        message_media = grouped_media.get(index)
        if role == "tool":
            if message_media:
                pending_tool_media.append(message_media)
            next_is_tool = index + 1 < len(messages) and messages[index + 1]["role"] == "tool"
            if not next_is_tool:
                for values in pending_tool_media:
                    append_media(values, source_role="tool")
                pending_tool_media.clear()
        elif message_media:
            append_media(message_media, source_role=role)
    append_configuration(len(messages))
    return items


def _responses_replay_items(raw_output: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_output, list):
        return []
    replay: list[dict[str, Any]] = []
    for item in raw_output:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "reasoning" and item.get("encrypted_content"):
            value: dict[str, Any] = {
                "type": "reasoning",
                "summary": item["summary"] if isinstance(item.get("summary"), list) else [],
                "encrypted_content": item["encrypted_content"],
            }
            if item.get("id"):
                value["id"] = item["id"]
            replay.append(value)
        elif item_type == "function_call":
            replay.append(
                {
                    "type": "function_call",
                    "call_id": item.get("call_id") or item.get("id"),
                    "name": item.get("name") or "",
                    "arguments": item.get("arguments"),
                }
            )
        elif item_type == "message":
            content = [
                {"type": "output_text", "text": part.get("text") or ""}
                for part in item.get("content") or []
                if isinstance(part, dict) and part.get("type") == "output_text"
            ]
            if content:
                message = {"role": "assistant", "content": content}
                if item.get("phase") in ("final_answer", "commentary"):
                    message["phase"] = item["phase"]
                replay.append(message)
    return replay


def _responses_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", **tool, "strict": False} for tool in tools]


def _responses_body(
    request: ProviderRequest, extra_body: dict[str, Any] | None = None,
    *,
    reasoning_token_estimates: dict[int, int] | None = None,
) -> dict[str, Any]:
    input_items = _responses_input(
        request.messages, request.continuation_scope, request.media,
        reasoning_token_estimates=reasoning_token_estimates,
        configuration_updates=request.configuration_updates,
        omit_reasoning=request.responses_reasoning_rejected,
    )
    body: dict[str, Any] = {
        "model": request.model,
        "input": input_items,
        "stream": request.stream,
        "store": False,
    }
    if request.max_output_tokens is not None:
        body["max_output_tokens"] = request.max_output_tokens
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.tools:
        body["tools"] = _responses_tools(request.tools)
        body["tool_choice"] = request.tool_choice
        if request.supports_parallel_tool_calls:
            body["parallel_tool_calls"] = True
    reasoning = {}
    if request.reasoning_summary:
        reasoning["summary"] = "auto"
    if request.reasoning_effort is not None:
        reasoning["effort"] = request.reasoning_effort.value
    if reasoning:
        body["reasoning"] = reasoning
    if request.prompt_cache_key:
        body["prompt_cache_key"] = request.prompt_cache_key
    if request.service_tier is not None:
        body["service_tier"] = request.service_tier
    body["include"] = ["reasoning.encrypted_content"]
    if extra_body:
        body.update(extra_body)
    return body


def _normalize_usage(raw_usage: Any) -> dict[str, int]:
    if not isinstance(raw_usage, dict):
        return {}
    aliases = {
        "input_tokens": ("input_tokens", "prompt_tokens"),
        "output_tokens": ("output_tokens", "completion_tokens"),
        "total_tokens": ("total_tokens",),
        "cached_input_tokens": ("prompt_cache_hit_tokens",),
    }
    usage: dict[str, int] = {}
    for normalized, keys in aliases.items():
        value = next((raw_usage.get(key) for key in keys if isinstance(raw_usage.get(key), int)), None)
        if value is not None:
            usage[normalized] = value
    output_details = raw_usage.get("output_tokens_details") or raw_usage.get(
        "completion_tokens_details"
    )
    if isinstance(output_details, dict) and isinstance(output_details.get("reasoning_tokens"), int):
        usage["reasoning_tokens"] = output_details["reasoning_tokens"]
    input_details = raw_usage.get("input_tokens_details") or raw_usage.get(
        "prompt_tokens_details"
    )
    if isinstance(input_details, dict) and isinstance(input_details.get("cached_tokens"), int):
        usage["cached_input_tokens"] = input_details["cached_tokens"]
    if isinstance(input_details, dict) and isinstance(
        input_details.get("cache_write_tokens"), int
    ):
        usage["cache_write_input_tokens"] = input_details["cache_write_tokens"]
    return usage


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _safe_provider_text(value: Any, *, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    cleaned = _DATA_URL.sub("[data URL redacted]", cleaned)
    cleaned = _BEARER_TOKEN.sub("Bearer [redacted]", cleaned)
    cleaned = _URL_QUERY.sub(r"\1?[query redacted]", cleaned)
    if _SENSITIVE_PROVIDER_TEXT.search(cleaned):
        return "[sensitive provider message redacted]"
    return cleaned[:limit] or None


def _provider_error_code(error: Any) -> str | None:
    if not isinstance(error, dict):
        return None
    if error.get("code") == "invalid_encrypted_content":
        return "provider.invalidEncryptedContent"
    if any(
        error.get(key) in (
            "context_length_exceeded", "context_window_exceeded", "exceed_context_size_error"
        )
        for key in ("code", "type")
    ):
        return "agent.contextWindowExceeded"
    if error.get("code") == "rate_limit_exceeded":
        return "provider.rateLimited"
    if error.get("type") == "rate_limit_error":
        return "provider.rateLimited"
    if error.get("type") == "invalid_request_error" and str(error.get("message", "")).casefold().startswith("prompt is too long"):
        return "agent.contextWindowExceeded"
    return None


async def _ensure_success(
    response: httpx.Response, *, redact_errors: bool = False, diagnostic: dict | None = None,
) -> None:
    if diagnostic is not None:
        diagnostic.update(stage="receive", statusCode=response.status_code)
    if response.is_success or (not redact_errors and response.status_code < 400):
        return
    await response.aread()
    error: Any = None
    non_json_message: str | None = None
    try:
        payload = json.loads(response.content, object_pairs_hook=unique_fields)
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
    except (json.JSONDecodeError, UnicodeDecodeError):
        if not redact_errors:
            non_json_message = response.text
    except (ValueError, RecursionError):
        # Ambiguous JSON cannot classify a rejection or provide a safe log message.
        pass
    if not redact_errors:
        details = error or {}
        try:
            endpoint = response.request.url.path
        except RuntimeError:
            endpoint = None
        request_id = next(
            (
                value
                for header in _PROVIDER_REQUEST_ID_HEADERS
                if (value := _safe_provider_text(response.headers.get(header), limit=200))
            ),
            None,
        )
        logger.warning(
            "Provider request failed (status=%s, endpoint=%r, type=%r, code=%r, "
            "param=%r, request_id=%r, message=%r)",
            response.status_code,
            endpoint,
            _safe_provider_text(details.get("type"), limit=80),
            _safe_provider_text(details.get("code"), limit=80),
            _safe_provider_text(details.get("param"), limit=80),
            request_id,
            _safe_provider_text(details.get("message", non_json_message), limit=500),
        )
    raise ProviderError(
        f"Provider request failed with HTTP {response.status_code}",
        status_code=response.status_code,
        code=_provider_error_code(error),
        retry_after=_retry_after(response.headers.get("Retry-After")),
        provider_error=error,
    )


async def discover_models(
    *,
    base_url: str,
    api_key: str | None,
    timeout: float = 30,
) -> list[DiscoveredModel]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": f"MatoLoop/{__version__}"}) as client:
            response = await client.get(f"{base_url.rstrip('/')}/models", headers=headers)
            await _ensure_success(response)
    except httpx.RequestError as exc:
        raise ProviderError(
            "Provider model discovery network request failed", code="provider.unavailable"
        ) from exc
    try:
        parsed = _ModelListResponse.model_validate(parse_provider_object(response.content))
    except (ValidationError, TypeError) as exc:
        raise ProviderError(
            "Provider returned an invalid model list", code="provider.invalidResponse"
        ) from exc
    return parsed.data


def _reasoning_summary(item: dict[str, Any]) -> str:
    parts = item.get("summary") or []
    if not isinstance(parts, list):
        return ""
    return "\n\n".join(
        str(part.get("text") or "").strip()
        for part in parts
        if isinstance(part, dict)
        and part.get("type") in {"summary_text", "text"}
        and str(part.get("text") or "").strip()
    )


def _public_reasoning(
    text: str,
    *,
    kind: str,
    usage: dict[str, int],
    observed_duration_ms: int | None = None,
) -> PublicReasoning | None:
    value = text.strip()
    if not value:
        return None
    return PublicReasoning(
        text=value,
        kind=kind,
        reasoning_tokens=usage.get("reasoning_tokens"),
        observed_duration_ms=observed_duration_ms,
    )


def _normalize_finish_reason(value: Any) -> str | None:
    if value is None:
        return None
    reason = str(value)
    if reason in {"length", "max_tokens", "max_output_tokens"}:
        return "length"
    return reason


def _chat_choice(data: dict) -> dict:
    choices = data.get("choices", [])
    if not isinstance(choices, list) or len(choices) > 1 or (choices and (not isinstance(choices[0], dict) or not choices[0])):
        raise ProviderError("Invalid provider choices", code="provider.invalidResponse")
    if not choices:
        return {}
    choice = choices[0]
    index = choice.get("index", 0)
    if type(index) is not int or index != 0:
        raise ProviderError("Ambiguous provider choice", code="provider.invalidResponse")
    return choice


def _chat_calls(message: dict) -> list[dict]:
    calls = message.get("tool_calls")
    if calls is None:
        return []
    if not isinstance(calls, list) or any(
        not isinstance(item, dict) or item.get("type") not in (None, "function")
        or not isinstance(item.get("function", {}), dict) for item in calls
    ):
        raise ProviderError("Invalid provider tool calls", code="provider.invalidResponse")
    return calls


def _chat_call_delta(calls: dict[int, dict], fragments: list[dict]) -> None:
    seen = set()
    for fragment in fragments:
        index = fragment.get("index", 0)
        if (type(index) is not int or index < 0 or index in seen
                or "index" not in fragment and (len(fragments) != 1 or calls.keys() - {0})
                or index and calls.get(0, {}).get("implicit")):
            raise ProviderError("Ambiguous provider tool index", code="provider.invalidResponse")
        seen.add(index)
        item = calls.setdefault(index, {"function": {}})
        if "index" not in fragment:
            item["implicit"] = True
        if (call_id := fragment.get("id")) is not None and call_id != "":
            if not isinstance(call_id, str) or item.get("id", call_id) != call_id:
                raise ProviderError("Conflicting provider tool identity", code="provider.invalidResponse")
            item["id"] = call_id
        function = item["function"]
        for field in ("name", "arguments"):
            part = fragment.get("function", {}).get(field)
            if part is not None:
                if not isinstance(part, str):
                    raise ProviderError("Invalid provider tool fragment", code="provider.invalidResponse")
                function[field] = function.get(field, "") + part


def _chat_result(data: dict[str, Any], *, observed_duration_ms: int | None = None) -> ProviderResult:
    choice = _chat_choice(data)
    message = choice.get("message", {})
    if not isinstance(message, dict):
        raise ProviderError("Invalid provider message", code="provider.invalidResponse")
    raw_content = message.get("content") or ""
    content, tagged_reasoning = split_tagged_reasoning(
        raw_content if isinstance(raw_content, str) else "", final=True
    )
    explicit_reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
    reasoning_text = "\n\n".join(
        item for item in (explicit_reasoning, tagged_reasoning) if isinstance(item, str) and item.strip()
    )
    usage = _normalize_usage(data.get("usage"))
    tool_calls = []
    for item in _chat_calls(message):
        function = item.get("function") or {}
        tool_calls.append(parse_tool_call(item.get("id"), function.get("name"), function.get("arguments")))
    provider_data = {}
    if isinstance(explicit_reasoning, str) and explicit_reasoning:
        provider_data["chat_reasoning_content"] = explicit_reasoning
    if isinstance(message.get("reasoning_details"), list):
        provider_data["chat_reasoning_details"] = message["reasoning_details"]
    return ProviderResult(
        content=content,
        tool_calls=tool_calls,
        provider_data=provider_data,
        usage=usage,
        finish_reason=_normalize_finish_reason(choice.get("finish_reason")),
        reasoning=_public_reasoning(reasoning_text, kind="content", usage=usage, observed_duration_ms=observed_duration_ms),
    ).validate_tool_calls()


def _responses_finish_reason(data: dict[str, Any]) -> str | None:
    status = data.get("status")
    details = data.get("incomplete_details")
    if details is not None and not isinstance(details, dict):
        raise ProviderError("Invalid provider completion details", code="provider.invalidResponse")
    reason = (details or {}).get("reason")
    if status in (None, "incomplete") and reason == "max_output_tokens":
        return "length"
    if status not in (None, "completed") or reason is not None:
        raise ProviderError("Provider response incomplete", code="provider.invalidResponse")
    return "stop" if status else None


def terminal_response(event: dict) -> dict:
    response = event.get("response", {})
    if not isinstance(response, dict):
        raise ProviderError("Invalid provider response", code="provider.invalidResponse")
    expected = event["type"].removeprefix("response.")
    if response.get("status") not in (None, expected):
        raise ProviderError("Conflicting provider completion status", code="provider.invalidResponse")
    return {**response, "status": expected}


def _failed_response_error(
    data: dict[str, Any], *, redact_errors: bool = False,
    status_code: int | None = None, retry_after: float | None = None,
) -> ProviderError:
    error = data.get("error")
    details = error if isinstance(error, dict) else {"message": error}
    code = _provider_error_code(error)
    raw_code = details.get("code")
    if status_code is None and type(raw_code) is int and 400 <= raw_code <= 599:
        status_code = raw_code
    if status_code is None and "server_error" in (raw_code, details.get("type")):
        status_code = 503
    if status_code is None and details.get("type") == "overloaded_error":
        status_code = 529
    if not redact_errors:
        logger.warning(
            "Provider response failed (type=%r, code=%r, param=%r, message=%r)",
            _safe_provider_text(details.get("type"), limit=80),
            status_code or _safe_provider_text(raw_code, limit=80),
            _safe_provider_text(details.get("param"), limit=80),
            _safe_provider_text(details.get("message"), limit=500),
        )
    return ProviderError(
        "Provider response failed",
        status_code=(
            400 if code == "agent.contextWindowExceeded"
            else 429 if code == "provider.rateLimited"
            else status_code
        ),
        code=code,
        retry_after=retry_after,
        provider_error=details,
    )


def _validate_output_item(item: Any) -> None:
    if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not item["type"]:
        raise ProviderError("Invalid provider output item", code="provider.invalidResponse")
    if item["type"] == "message":
        parts = item.get("content", [])
        if not isinstance(parts, list) or not all(
            isinstance(part, dict) and (part.get("type") != "output_text" or isinstance(part.get("text"), str))
            for part in parts
        ):
            raise ProviderError("Invalid provider message content", code="provider.invalidResponse")


def record_completed_item(done: dict[int, dict], event: dict) -> None:
    """Use output order, not network arrival order, for both replay and socket checkpoints."""
    index = event.get("output_index", len(done))
    if type(index) is not int or index < 0 or index in done:
        raise ProviderError("Ambiguous provider output order", code="provider.invalidResponse")
    _validate_output_item(event.get("item"))
    # Keep wire indices distinct from the arrival order used by compatible servers.
    done[index] = {**event["item"], "output_index": event.get("output_index")}


def terminal_output(data: dict) -> list[dict]:
    output = data.get("output", [])
    if not isinstance(output, list):
        raise ProviderError("Invalid provider output", code="provider.invalidResponse")
    for item in output:
        _validate_output_item(item)
    return output


def completed_output(done: dict[int, dict], *, terminal_output: list) -> list[dict]:
    if not isinstance(terminal_output, list) or max(done, default=-1) >= (len(terminal_output) or len(done)):
        raise ProviderError("Missing provider output items", code="provider.invalidResponse")
    return [done[i] for i in sorted(done)]


def _matches_completed_item(item: dict, terminal: dict) -> bool:
    kind = item.get("type")
    if not kind or kind != terminal.get("type"):
        return False
    if item.get("id") is not None and terminal.get("id") is not None and item["id"] != terminal["id"]:
        return False
    if kind == "function_call":
        return (item.get("status") in (None, "completed")
                and item.get("call_id", item.get("id")) == terminal.get("call_id", terminal.get("id"))
                and item.get("name") == terminal.get("name")
                and same_tool_arguments(item.get("arguments"), terminal.get("arguments")))
    if kind == "message":
        return (item.get("phase") in (None, terminal.get("phase"))
                and _responses_text([item]) == _responses_text([terminal]))
    return True


def _validate_completed_subset(done: list[dict], terminal: list[dict]) -> None:
    # Partial done events corroborate individual slots. Never fill gaps by
    # appending to the terminal list or use this comparison for a socket delta.
    previous = -1
    for position, item in enumerate(done):
        index = item.get("output_index")
        if index is None:
            if len(done) == len(terminal):
                index = position
            else:
                matches = [i for i, candidate in enumerate(terminal) if _matches_completed_item(item, candidate)]
                if len(matches) != 1:
                    raise ProviderError("Ambiguous provider output item", code="provider.invalidResponse")
                index = matches[0]
        if (type(index) is not int or not previous < index < len(terminal)
                or not _matches_completed_item(item, terminal[index])):
            raise ProviderError("Conflicting provider output item", code="provider.invalidResponse")
        previous = index


def _responses_calls(
    items: list[dict], fragments: dict[str, dict],
) -> list[ToolCall]:
    # Only finished output items establish calls and execution order. Added items
    # and argument deltas can corroborate them, never create additional calls.
    pending = fragments.copy()
    calls = []
    seen = set()
    for index, item in enumerate(items):
        if item.get("type") != "function_call":
            continue
        call_id = item.get("call_id", item.get("id"))
        key = item.get("id", call_id)
        name = item.get("name")
        if (not all(isinstance(value, str) and value.strip() for value in (key, call_id, name))
                or item.get("status") not in (None, "completed") or key in seen or call_id in seen):
            raise ProviderError("Invalid provider function call", code="provider.invalidResponse")
        seen.update((key, call_id))
        fragment = pending.pop(key, None) or pending.pop(call_id, None)
        arguments = item.get("arguments")
        if fragment:
            if (fragment.get("call_id") not in (None, call_id) or fragment.get("name") not in (None, "", name)
                    or fragment.get("id") not in (None, key) or fragment.get("output_index", index) != index):
                raise ProviderError("Conflicting provider function call", code="provider.invalidResponse")
            observed = fragment.get("arguments")
            if "arguments" not in item:
                arguments = observed
            elif observed not in (None, "") and not same_tool_arguments(arguments, observed):
                raise ProviderError("Conflicting provider arguments", code="provider.invalidResponse")
        call = parse_tool_call(call_id, name, arguments)
        # Preserve argument diagnostics for legacy delta-only arguments. Never
        # recover a new call by normalizing missing or malformed final arguments to {}.
        if call.arguments_status != "parsed" and (not fragment or "arguments" in item):
            raise ProviderError("Invalid provider arguments", code="provider.invalidResponse")
        calls.append(call)
    if pending:
        raise ProviderError("Unfinished provider function call", code="provider.invalidResponse")
    return calls


def _responses_text(items: list[dict]) -> str:
    return "".join(
        part["text"] for item in items if item.get("type") == "message"
        for part in item.get("content") or []
        if isinstance(part, dict) and part.get("type") == "output_text" and isinstance(part.get("text"), str)
    )


def _response_cache_evidence(data: dict[str, Any]) -> dict[str, Any]:
    """Optional provider observations only. Never copy IDs, input items or free-form values."""
    evidence = {}
    comparison = data.get("prompt_cache_diagnostics")
    if isinstance(comparison, dict) and comparison.get("type") in (
        "cache_hit", "cache_miss", "comparison_response_not_found", "unavailable",
    ):
        evidence["providerComparison"] = comparison["type"]
        if comparison["type"] == "cache_miss" and comparison.get("reason") in (
            "model_changed", "prompt_cache_key_changed", "tools_changed", "text_format_changed",
            "reasoning_effort_changed", "verbosity_changed", "context_compacted", "input_changed", "service_tier_changed",
        ):
            evidence["providerMissReason"] = comparison["reason"]
    transformations = data.get("input_transformations")
    if isinstance(transformations, list):
        removed = {}
        for item in transformations:
            if not isinstance(item, dict) or item.get("type") != "reasoning" or item.get("action") != "removed":
                continue
            reason = item.get("reason")
            if reason not in ("prefix_mismatch", "turn_boundary", "model_mismatch", "organization_mismatch", "end_user_mismatch"):
                reason = "other"
            removed[reason] = removed.get(reason, 0) + 1
        evidence["reasoningRemoved"] = removed
    return evidence


def _responses_result(
    data: dict[str, Any], *, redact_errors: bool = False, done_items: list[dict] | None = None,
    fragments: dict[str, dict] | None = None, streamed_text: str = "", streamed_summary: str = "",
    observed_duration_ms: int | None = None, streamed_reasoning: str = "",
) -> ProviderResult:
    status = data.get("status")
    if status == "failed" or data.get("error"):
        raise _failed_response_error(data, redact_errors=redact_errors)
    finish_reason = _responses_finish_reason(data)
    terminal = terminal_output(data)
    done = done_items or []
    output = terminal or done
    text = _responses_text(output)
    tool_calls = []
    if finish_reason != "length":
        tool_calls = _responses_calls(output, fragments or {})
        if terminal and done:
            _validate_completed_subset(done, terminal)

    # Compare the raw prefix before splitting tags: a delta can stop inside a tag.
    # A conflicting completion cannot replace displayed text or authorize a call.
    if streamed_text and (finish_reason == "length" or not text.startswith(streamed_text)):
        if tool_calls and text:
            raise ProviderError("Conflicting provider text", code="provider.invalidResponse")
        text = streamed_text
    content, tagged = split_tagged_reasoning(text, final=True)
    replay_items = _responses_replay_items(output)
    provider_data = _responses_replay_data(replay_items, content, tool_calls)
    summaries = []
    for item in output:
        if item.get("type") == "reasoning":
            if summary := _reasoning_summary(item):
                summaries.append(summary)
    summary = "\n\n".join(summaries) or streamed_summary
    # Keep one public channel throughout the stream, never opaque replay state.
    explicit = streamed_reasoning or ("" if summary else "".join(
        part["text"] for item in output if item.get("type") == "reasoning"
        for part in item.get("content") or []
        if isinstance(part, dict) and part.get("type") == "reasoning_text" and isinstance(part.get("text"), str)
    ))
    usage = _normalize_usage(data.get("usage"))
    return ProviderResult(
        content=content,
        tool_calls=tool_calls,
        provider_data=provider_data,
        cache_diagnostic=_response_cache_evidence(data),
        usage=usage,
        finish_reason=finish_reason,
        reasoning=_public_reasoning(
            "\n\n".join(value for value in (explicit or summary, tagged) if value.strip()),
            kind="content" if explicit or tagged else "summary",
            usage=usage, observed_duration_ms=observed_duration_ms,
        ),
    ).validate_tool_calls()


async def chat_completions(
    *,
    base_url: str,
    api_key: str | None,
    request: ProviderRequest,
    on_delta: DeltaCallback | None,
    on_reasoning: ReasoningDeltaCallback | None = None,
    extra_headers: Mapping[str, str] | None = None,
    redact_errors: bool = False,
    read_reported_usage: ReportedUsageReader | None = None,
) -> ProviderResult:
    headers = {"Content-Type": "application/json", **(extra_headers or {})}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = await asyncio.to_thread(
        _chat_body, request, direct_thinking_options=_direct_thinking_options(base_url)
    )
    url = f"{base_url.rstrip('/')}/chat/completions"
    if request.observe_body:
        await request.observe_body(body)
    diagnostic = request.begin_http_diagnostic()
    async with httpx.AsyncClient(timeout=request.timeout, headers={"User-Agent": f"MatoLoop/{__version__}"}) as client:
        if request.media:
            client.event_hooks["request"].append(_check_media_request_size)
        if not request.stream:
            response = await client.post(url, headers=headers, json=body)
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            data = parse_provider_object(response.content)
            result = _chat_result(data)
            if read_reported_usage is not None:
                result.reported_usage = read_reported_usage(data)
            if on_reasoning and result.reasoning:
                await on_reasoning(result.reasoning.text, result.reasoning.kind)
            if on_delta and result.content:
                await on_delta(result.content)
            return result

        explicit_reasoning_parts: list[str] = []
        reasoning_details: list[dict[str, Any]] = []
        splitter = TaggedReasoningStream()
        terminal_delta: dict | None = None
        calls: dict[int, dict[str, Any]] = {}
        usage = None
        reported_usage = None
        finish_reason: str | None = None
        reasoning_started_at: float | None = None
        reasoning_finished_at: float | None = None
        async with client.stream("POST", url, headers=headers, json=body) as response:
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            done_event = {}
            async for event in _sse_events(
                response, redact_errors=redact_errors, diagnostic=diagnostic, typed=False, done_event=done_event,
            ):
                if event is done_event:
                    break
                if read_reported_usage is not None:
                    reported_usage = read_reported_usage(event) or reported_usage
                if event.get("usage"):
                    usage = event["usage"]
                choice = _chat_choice(event)
                if not choice:
                    continue
                if diagnostic is not None:
                    diagnostic["responseStarted"] = True
                delta = choice.get("delta", {})
                # MiniMax repeats the terminal choice on the extra usage chunk.
                # Never replay calls or accept new content after completion.
                if (terminal_delta is not None and choice.get("finish_reason") == finish_reason
                        and isinstance(delta, dict) and delta.keys() <= {"role", "content"}
                        and delta.get("role") in (None, "assistant")
                        and delta.get("content") in (None, "", terminal_delta.get("content"))
                        and _normalize_usage(event.get("usage"))):
                    terminal_delta = None
                    continue
                if not isinstance(delta, dict) or finish_reason and delta:
                    raise ProviderError("Invalid provider delta", code="provider.invalidResponse")
                if (reason := choice.get("finish_reason")) is not None:
                    if not isinstance(reason, str) or not reason.strip() or finish_reason:
                        raise ProviderError("Invalid provider finish reason", code="provider.invalidResponse")
                    finish_reason = reason
                    if request.include_usage and base_url.rstrip("/") == MINIMAX_BASE_URL and not usage:
                        terminal_delta = delta
                reasoning_delta = delta.get("reasoning_content") or delta.get("reasoning") or ""
                if isinstance(reasoning_delta, str) and reasoning_delta:
                    if reasoning_started_at is None:
                        reasoning_started_at = time.monotonic()
                    explicit_reasoning_parts.append(reasoning_delta)
                    if on_reasoning:
                        await on_reasoning(reasoning_delta, "content")
                details = delta.get("reasoning_details")
                if isinstance(details, list):
                    reasoning_details.extend(item for item in details if isinstance(item, dict))
                text = delta.get("content")
                if text:
                    answer_delta, tagged_reasoning_delta = splitter.add(str(text))
                    if tagged_reasoning_delta:
                        if reasoning_started_at is None:
                            reasoning_started_at = time.monotonic()
                        if on_reasoning:
                            await on_reasoning(tagged_reasoning_delta, "content")
                    if answer_delta:
                        if reasoning_started_at is not None and reasoning_finished_at is None:
                            reasoning_finished_at = time.monotonic()
                        if on_delta:
                            await on_delta(answer_delta)
                if fragments := _chat_calls(delta):
                    if not calls and request.on_tool_signal is not None:
                        request.on_tool_signal()
                    _chat_call_delta(calls, fragments)
            else:
                if calls and not finish_reason:
                    raise ProviderError("Chat stream ended before completion", code="provider.connectionInterrupted")

    if max(calls, default=-1) >= len(calls):
        raise ProviderError("Missing provider tool index", code="provider.invalidResponse")
    duration_ms = None
    if reasoning_started_at is not None:
        reasoning_finished_at = reasoning_finished_at or time.monotonic()
        duration_ms = round((reasoning_finished_at - reasoning_started_at) * 1000)
    message = {"content": splitter.raw, "reasoning_content": "".join(explicit_reasoning_parts),
               "tool_calls": [calls[i] for i in sorted(calls)]}
    if reasoning_details:
        message["reasoning_details"] = reasoning_details
    result = _chat_result({"choices": [{"message": message, "finish_reason": finish_reason}], "usage": usage},
                          observed_duration_ms=duration_ms)
    result.reported_usage = reported_usage
    return result


async def responses_api(
    *,
    url: str,
    headers: dict[str, str],
    request: ProviderRequest,
    on_delta: DeltaCallback | None,
    on_reasoning: ReasoningDeltaCallback | None = None,
    extra_body: dict[str, Any] | None = None,
    on_response_headers: Callable[[Mapping[str, str]], None] | None = None,
    on_codex_quota_headers: Callable[[Mapping[str, str]], Awaitable[None]] | None = None,
    on_codex_rate_limits: Callable[[Mapping[str, object]], Awaitable[None]] | None = None,
    responses_websocket: bool = False,
    redact_errors: bool = False,
    read_reported_usage: ReportedUsageReader | None = None,
) -> ProviderResult:
    body = await asyncio.to_thread(_responses_body, request, extra_body)
    codex = request.continuation_scope.get("adapterType") == "openai-codex"
    redact_errors = redact_errors or codex
    if request.observe_body:
        await request.observe_body(body)
    async with httpx.AsyncClient(timeout=request.timeout, headers={"User-Agent": f"MatoLoop/{__version__}"}) as client:
        if request.media:
            client.event_hooks["request"].append(_check_media_request_size)
        if not request.stream:
            diagnostic = request.begin_http_diagnostic()
            response = await client.post(url, headers=headers, json=body)
            if on_codex_quota_headers and (response.is_success or response.status_code == 429):
                await on_codex_quota_headers(response.headers)
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            if on_response_headers:
                on_response_headers(response.headers)
            data = parse_provider_object(response.content)
            result = _responses_result(data, redact_errors=redact_errors)
            if read_reported_usage is not None:
                result.reported_usage = read_reported_usage(data)
            if result.tool_calls and request.on_tool_signal:
                request.on_tool_signal()
            if on_reasoning and result.reasoning:
                await on_reasoning(result.reasoning.text, result.reasoning.kind)
            if on_delta and result.content:
                await on_delta(result.content)
            return result

        reasoning_parts: list[str] = []
        reasoning_kind = "summary"
        splitter = TaggedReasoningStream()
        fragments: dict[str, dict] = {}
        done: dict[int, dict] = {}
        tool_signaled = False
        response_data: dict[str, Any] = {}
        reported_usage = None
        reasoning_started_at: float | None = None
        reasoning_finished_at: float | None = None

        async def http_events():
            diagnostic = request.begin_http_diagnostic()
            async with client.stream("POST", url, headers=headers, json=body) as response:
                if on_codex_quota_headers and (response.is_success or response.status_code == 429):
                    await on_codex_quota_headers(response.headers)
                await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
                if on_response_headers:
                    on_response_headers(response.headers)
                async for event in _sse_events(
                    response, redact_errors=redact_errors, diagnostic=diagnostic,
                    done_event=None if codex else {"type": "response.completed", "response": {}},
                ):
                    yield event

        if responses_websocket:
            from mato_loop_backend.providers import responses_socket

            request.responses_websocket_attempt = True
            scope = request.continuation_scope
            if not codex and request.usage_context is not None:
                scope = {**scope, "sessionId": str(request.usage_context.session_id),
                         "userId": str(request.usage_context.user_id)}
            events = responses_socket.events(url=url, headers=headers, scope=scope,
                                            body=body, timeout=request.timeout, replay=_responses_replay_items,
                                            diagnostic=request.transport_diagnostic,
                                            on_response_headers=on_response_headers)
        else:
            events = http_events()
        async with aclosing(events):
            async for event in events:
                if read_reported_usage is not None:
                    reported_usage = read_reported_usage(event) or reported_usage
                event_type = event.get("type")
                if "output_index" in event and (type(event["output_index"]) is not int or event["output_index"] < 0):
                    raise ProviderError("Invalid provider output index", code="provider.invalidResponse")
                if event_type == "codex.rate_limits" and on_codex_rate_limits is not None:
                    await on_codex_rate_limits(event)
                elif event_type == "response.output_text.delta":
                    text = event.get("delta")
                    if not isinstance(text, str):
                        raise ProviderError("Invalid provider text delta", code="provider.invalidResponse")
                    # Leading whitespace may belong to a tagged prefix, not to the answer.
                    if not splitter.emitted_answer and not splitter.emitted_reasoning and not text.strip():
                        splitter.raw += text
                        continue
                    answer_delta, tagged_reasoning_delta = splitter.add(text)
                    if tagged_reasoning_delta:
                        if reasoning_started_at is None:
                            reasoning_started_at = time.monotonic()
                        if on_reasoning:
                            await on_reasoning(tagged_reasoning_delta, "content")
                    if answer_delta:
                        if reasoning_started_at is not None and reasoning_finished_at is None:
                            reasoning_finished_at = time.monotonic()
                        if on_delta:
                            await on_delta(answer_delta)
                elif event_type == "response.reasoning_summary_part.added":
                    if reasoning_parts and reasoning_kind == "summary":
                        reasoning_parts.append("\n\n")
                        if on_reasoning:
                            await on_reasoning("\n\n", "summary")
                elif event_type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                    kind = "content" if event_type == "response.reasoning_text.delta" else "summary"
                    if reasoning_parts and kind != reasoning_kind:
                        continue
                    text = event.get("delta") or ""
                    if isinstance(text, str) and text:
                        if reasoning_started_at is None:
                            reasoning_started_at = time.monotonic()
                        reasoning_kind = kind
                        reasoning_parts.append(text)
                        if on_reasoning:
                            await on_reasoning(text, kind)
                elif event_type in ("response.output_item.added", "response.output_item.done"):
                    item = event.get("item")
                    if not isinstance(item, dict):
                        raise ProviderError("Invalid provider output item", code="provider.invalidResponse")
                    if event_type == "response.output_item.done":
                        record_completed_item(done, event)
                    if item.get("type") == "function_call":
                        if not tool_signaled and request.on_tool_signal:
                            request.on_tool_signal()
                        tool_signaled = True
                        if event_type == "response.output_item.added":
                            key = str(item.get("id") or item.get("call_id"))
                            if key in fragments:
                                raise ProviderError("Duplicate provider function call", code="provider.invalidResponse")
                            fragments[key] = dict(item)
                            if "output_index" in event:
                                fragments[key]["output_index"] = event["output_index"]
                elif event_type in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
                    if not tool_signaled and request.on_tool_signal:
                        request.on_tool_signal()
                    tool_signaled = True
                    key = str(event.get("item_id") or event.get("call_id"))
                    fragment = fragments.setdefault(key, {"id": event.get("item_id"), "call_id": event.get("call_id")})
                    for field in ("name", "call_id", "output_index"):
                        if event.get(field) is not None:
                            if fragment.get(field) not in (None, "", event[field]):
                                raise ProviderError("Conflicting provider function call", code="provider.invalidResponse")
                            fragment[field] = event[field]
                    previous = fragment.get("arguments")
                    if previous is None:
                        previous = ""
                    if event_type == "response.function_call_arguments.done":
                        arguments = event.get("arguments")
                        if (parse_tool_arguments(arguments)[1] != "parsed"
                                or previous != "" and not same_tool_arguments(arguments, previous)):
                            raise ProviderError("Conflicting provider arguments", code="provider.invalidResponse")
                        fragment["arguments"] = arguments
                    else:
                        part = event.get("delta")
                        if not isinstance(previous, str) or not isinstance(part, str):
                            raise ProviderError("Invalid provider arguments", code="provider.invalidResponse")
                        fragment["arguments"] = previous + part
                elif event_type in {
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                }:
                    response_data = terminal_response(event)
                    if read_reported_usage is not None:
                        reported_usage = read_reported_usage(response_data) or reported_usage
                    break

            else:
                if codex or responses_websocket or tool_signaled:
                    raise ProviderError("Stream ended before a terminal event", code="provider.connectionInterrupted")

    duration_ms = None
    if reasoning_started_at is not None:
        reasoning_finished_at = reasoning_finished_at or time.monotonic()
        duration_ms = round((reasoning_finished_at - reasoning_started_at) * 1000)
    result = _responses_result(
        response_data, redact_errors=redact_errors,
        done_items=completed_output(done, terminal_output=response_data.get("output", [])),
        fragments=fragments, streamed_text=splitter.raw,
        streamed_summary="".join(reasoning_parts) if reasoning_kind == "summary" else "",
        streamed_reasoning="".join(reasoning_parts) if reasoning_kind == "content" else "",
        observed_duration_ms=duration_ms,
    )
    result.reported_usage = reported_usage
    if result.tool_calls and not tool_signaled and request.on_tool_signal:
        request.on_tool_signal()
    if result.reasoning and on_reasoning:
        # A partial tag may have been held back by the incremental splitter.
        _, emitted_tagged = split_tagged_reasoning(splitter.raw) if splitter.emitted_reasoning else ("", "")
        emitted = "\n\n".join(value for value in ("".join(reasoning_parts), emitted_tagged) if value)
        if result.reasoning.text.startswith(emitted) and (remaining := result.reasoning.text[len(emitted):]):
            await on_reasoning(remaining, result.reasoning.kind)
    if on_delta and (remaining := result.content[splitter.emitted_answer:]):
        await on_delta(remaining)
    return result

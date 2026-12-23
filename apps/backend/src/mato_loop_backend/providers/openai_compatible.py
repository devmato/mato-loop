from __future__ import annotations

import asyncio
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
    replay_data,
    tool_arguments_json,
)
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
        architecture = value.get("architecture")
        if not isinstance(architecture, dict):
            architecture = {}
        if value.get("input_modalities") is None and isinstance(architecture.get("input_modalities"), list):
            value = {**value, "input_modalities": architecture["input_modalities"]}
        outputs = value.get("output_modalities", architecture.get("output_modalities"))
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
            "recipe",
            "supports_image_input",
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
    response: httpx.Response, *, redact_errors: bool = False, strict: bool = False,
    diagnostic: dict | None = None,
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
            return
        if not data:
            continue
        if diagnostic is not None:
            diagnostic["receivedEvent"] = True
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            if strict:
                raise ProviderError("Invalid provider stream event", code="provider.invalidResponse") from None
            continue
        if strict and (not isinstance(event, dict) or not isinstance(event.get("type"), str) and not event.get("error")):
            raise ProviderError("Invalid provider stream event", code="provider.invalidResponse")
        if isinstance(event, dict):
            if event.get("error") is not None or event.get("type") == "error":
                raise _failed_response_error(
                    event if "error" in event else {"error": event}, redact_errors=redact_errors
                )
            yield event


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


def _responses_input(
    messages: list[dict[str, Any]],
    continuation_scope: dict[str, str | None] | None = None,
    media: list[ProviderMedia] | None = None,
    *,
    reasoning_token_estimates: dict[int, int] | None = None,
    configuration_updates: dict[int, str] | None = None,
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

    for index, message in enumerate(messages):
        if index in (configuration_updates or {}):
            items.append({"type": "configuration_update", "reasoning": {"effort": configuration_updates[index]}})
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
            replay_items = []
            raw_items = saved_data.get("responses_output_items")
            for entry in raw_items if isinstance(raw_items, list) else ():
                if not isinstance(entry, dict):
                    continue
                if entry.get("type") == "reasoning":
                    if omit_reasoning:
                        continue
                    if not isinstance(entry.get("summary"), list):
                        entry = {**entry, "summary": []}
                replay_items.append(_ordered_replay(entry))
            if not has_tool_calls and any(entry.get("type") != "reasoning" for entry in replay_items):
                items.extend(replay_items)
            else:
                replayed_reasoning = [entry for entry in replay_items if entry.get("type") == "reasoning"]
                items.extend(replayed_reasoning)
                encrypted_reasoning = saved_data.get("reasoning_encrypted_content")
                if encrypted_reasoning and not replayed_reasoning and not omit_reasoning:
                    items.append(
                        {
                            "type": "reasoning",
                            "summary": [],
                            "encrypted_content": encrypted_reasoning,
                        }
                    )
                content_type = "output_text" if role == "assistant" else "input_text"
                if content:
                    item = {"role": role, "content": [{"type": content_type, "text": content}]}
                    position = len(items)
                    if role == "assistant":
                        phase = "commentary" if has_tool_calls else "final_answer"
                        legacy = ((continuation_scope or {}).get("adapterType") == "openai-codex"
                                  and message.get(f"codex_{phase}") is True)
                        saved_phase = saved_data.get("responses_phase")
                        if isinstance(saved_phase, dict):
                            before = saved_phase.get("reasoningBefore")
                            saved_phase = saved_phase.get("phase")
                            if saved_phase == phase and type(before) is int and 0 <= before < len(replayed_reasoning):
                                position = first_item + before
                        if saved_phase == phase or legacy or any(
                            saved.get("role") == "assistant" and saved.get("phase") == phase
                            and saved.get("content") == item["content"] for saved in replay_items
                        ):
                            item["phase"] = phase
                    items.insert(position, item)
                for call in message.get("tool_calls") or []:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call["id"],
                            "name": call["name"],
                            "arguments": tool_arguments_json(call),
                        }
                    )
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
    if len(messages) in (configuration_updates or {}):
        items.append({"type": "configuration_update", "reasoning": {"effort": configuration_updates[len(messages)]}})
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
                    "arguments": item.get("arguments") or "{}",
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


def _tool_call(id_: Any, name: Any, arguments: Any) -> ToolCall:
    if isinstance(arguments, dict):
        parsed_arguments = arguments
        status = "parsed"
    elif arguments is None or arguments == "":
        parsed_arguments = {}
        status = "missing" if arguments is None else "empty"
    else:
        try:
            parsed_arguments = json.loads(arguments or "{}")
        except (json.JSONDecodeError, TypeError):
            parsed_arguments = {"_raw": str(arguments or "")}
            status = "invalid_json"
        else:
            status = "parsed" if isinstance(parsed_arguments, dict) else "non_object"
    return ToolCall(
        id=str(id_ or ""), name=str(name or ""), arguments=parsed_arguments, arguments_status=status,
    )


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
        payload = response.json()
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
    except (json.JSONDecodeError, UnicodeDecodeError):
        if not redact_errors:
            non_json_message = response.text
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
        parsed = _ModelListResponse.model_validate(response.json())
    except (ValidationError, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise ProviderError(
            "Provider returned an invalid model list", code="provider.invalidResponse"
        ) from exc
    return parsed.data


def _response_json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderError("Provider returned invalid JSON", code="provider.invalidResponse") from exc
    if not isinstance(data, dict):
        raise ProviderError("Provider returned invalid JSON", code="provider.invalidResponse")
    return data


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


def _chat_result(data: dict[str, Any]) -> ProviderResult:
    choices = data.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") or {}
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
    for item in message.get("tool_calls") or []:
        function = item.get("function") or {}
        tool_calls.append(_tool_call(item.get("id"), function.get("name"), function.get("arguments")))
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
        reasoning=_public_reasoning(reasoning_text, kind="content", usage=usage),
    )


def _responses_finish_reason(data: dict[str, Any]) -> str | None:
    incomplete_reason = (data.get("incomplete_details") or {}).get("reason")
    if incomplete_reason == "max_output_tokens":
        return "length"
    if incomplete_reason:
        return str(incomplete_reason)
    status = data.get("status")
    if status == "completed":
        return "stop"
    return str(status) if status else None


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


def _responses_result(data: dict[str, Any], *, redact_errors: bool = False) -> ProviderResult:
    status = data.get("status")
    if status == "failed":
        raise _failed_response_error(data, redact_errors=redact_errors)
    incomplete_reason = (data.get("incomplete_details") or {}).get("reason")
    if status == "incomplete" and incomplete_reason != "max_output_tokens":
        raise ProviderError("Provider response incomplete", code="provider.invalidResponse")
    content_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    provider_data: dict[str, Any] = {}
    reasoning_summaries: list[str] = []
    tagged_reasoning_parts: list[str] = []
    replay_items = _responses_replay_items(data.get("output"))
    if replay_items:
        provider_data["responses_output_items"] = replay_items
    for item in data.get("output") or []:
        item_type = item.get("type")
        if item_type == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    content, tagged_reasoning = split_tagged_reasoning(part["text"], final=True)
                    content_parts.append(content)
                    if tagged_reasoning:
                        tagged_reasoning_parts.append(tagged_reasoning)
        elif item_type == "function_call":
            tool_calls.append(
                _tool_call(item.get("call_id") or item.get("id"), item.get("name"), item.get("arguments"))
            )
        elif item_type == "reasoning" and item.get("encrypted_content"):
            provider_data["reasoning_encrypted_content"] = item["encrypted_content"]
            summary = _reasoning_summary(item)
            if summary:
                reasoning_summaries.append(summary)
        elif item_type == "reasoning":
            summary = _reasoning_summary(item)
            if summary:
                reasoning_summaries.append(summary)
    usage = _normalize_usage(data.get("usage"))
    return ProviderResult(
        content="".join(content_parts),
        tool_calls=tool_calls,
        provider_data=provider_data,
        usage=usage,
        finish_reason=_responses_finish_reason(data),
        reasoning=_public_reasoning(
            "\n\n".join([*reasoning_summaries, *tagged_reasoning_parts]),
            kind="content" if tagged_reasoning_parts else "summary",
            usage=usage,
        ),
    )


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
        if not request.stream:
            response = await client.post(url, headers=headers, json=body)
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            data = _response_json(response)
            result = _chat_result(data)
            if read_reported_usage is not None:
                result.reported_usage = read_reported_usage(data)
            if on_reasoning and result.reasoning:
                await on_reasoning(result.reasoning.text, result.reasoning.kind)
            if on_delta and result.content:
                await on_delta(result.content)
            return result

        content_parts: list[str] = []
        explicit_reasoning_parts: list[str] = []
        reasoning_details: list[dict[str, Any]] = []
        splitter = TaggedReasoningStream()
        calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, int] = {}
        reported_usage = None
        finish_reason: str | None = None
        reasoning_started_at: float | None = None
        reasoning_finished_at: float | None = None
        async with client.stream("POST", url, headers=headers, json=body) as response:
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            async for event in _sse_events(response, redact_errors=redact_errors, diagnostic=diagnostic):
                if read_reported_usage is not None:
                    reported_usage = read_reported_usage(event) or reported_usage
                if event.get("usage"):
                    usage = _normalize_usage(event["usage"])
                choices = event.get("choices") or []
                if not choices:
                    continue
                if diagnostic is not None:
                    diagnostic["responseStarted"] = True
                choice = choices[0]
                if choice.get("finish_reason"):
                    finish_reason = _normalize_finish_reason(choice["finish_reason"])
                delta = choice.get("delta") or {}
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
                        content_parts.append(answer_delta)
                        if on_delta:
                            await on_delta(answer_delta)
                for fragment in delta.get("tool_calls") or []:
                    if not calls and request.on_tool_signal is not None:
                        request.on_tool_signal()
                    index = int(fragment.get("index", 0))
                    call = calls.setdefault(index, {"id": "", "name": "", "arguments": None})
                    call["id"] += fragment.get("id") or ""
                    function = fragment.get("function") or {}
                    call["name"] += function.get("name") or ""
                    if (part := function.get("arguments")) is not None:
                        call["arguments"] = (call["arguments"] or "") + (part or "")

    final_content, tagged_reasoning = splitter.finish()
    if final_content != "".join(content_parts):
        content_parts = [final_content]
    tool_calls = [
        _tool_call(call["id"], call["name"], call["arguments"]) for call in calls.values()
    ]
    reasoning_text = "\n\n".join(
        item for item in ("".join(explicit_reasoning_parts), tagged_reasoning) if item.strip()
    )
    duration_ms = None
    if reasoning_started_at is not None:
        reasoning_finished_at = reasoning_finished_at or time.monotonic()
        duration_ms = round((reasoning_finished_at - reasoning_started_at) * 1000)
    provider_data = {"chat_reasoning_details": reasoning_details} if reasoning_details else {}
    if explicit_reasoning_parts:
        provider_data["chat_reasoning_content"] = "".join(explicit_reasoning_parts)
    return ProviderResult(
        content="".join(content_parts),
        tool_calls=tool_calls,
        provider_data=provider_data,
        usage=usage,
        reported_usage=reported_usage,
        finish_reason=finish_reason,
        reasoning=_public_reasoning(
            reasoning_text,
            kind="content",
            usage=usage,
            observed_duration_ms=duration_ms,
        ),
    )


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
        if not request.stream:
            diagnostic = request.begin_http_diagnostic()
            response = await client.post(url, headers=headers, json=body)
            if on_codex_quota_headers and (response.is_success or response.status_code == 429):
                await on_codex_quota_headers(response.headers)
            await _ensure_success(response, redact_errors=redact_errors, diagnostic=diagnostic)
            if on_response_headers:
                on_response_headers(response.headers)
            data = _response_json(response)
            result = _responses_result(data, redact_errors=redact_errors)
            if read_reported_usage is not None:
                result.reported_usage = read_reported_usage(data)
            if on_reasoning and result.reasoning:
                await on_reasoning(result.reasoning.text, result.reasoning.kind)
            if on_delta and result.content:
                await on_delta(result.content)
            return result

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        splitter = TaggedReasoningStream()
        calls: dict[str, dict[str, Any]] = {}
        provider_data: dict[str, Any] = {}
        usage: dict[str, int] = {}
        reported_usage = None
        finish_reason: str | None = None
        replay_items: list[dict[str, Any]] = []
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
                async for event in _sse_events(response, redact_errors=redact_errors, strict=codex, diagnostic=diagnostic):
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
                if event_type == "codex.rate_limits" and on_codex_rate_limits is not None:
                    await on_codex_rate_limits(event)
                elif event_type == "response.output_text.delta":
                    text = event.get("delta") or ""
                    answer_delta, tagged_reasoning_delta = splitter.add(str(text))
                    if tagged_reasoning_delta:
                        if reasoning_started_at is None:
                            reasoning_started_at = time.monotonic()
                        if on_reasoning:
                            await on_reasoning(tagged_reasoning_delta, "content")
                    if answer_delta:
                        if reasoning_started_at is not None and reasoning_finished_at is None:
                            reasoning_finished_at = time.monotonic()
                        content_parts.append(answer_delta)
                        if on_delta:
                            await on_delta(answer_delta)
                elif event_type == "response.reasoning_summary_part.added":
                    if reasoning_parts:
                        reasoning_parts.append("\n\n")
                        if on_reasoning:
                            await on_reasoning("\n\n", "summary")
                elif event_type == "response.reasoning_summary_text.delta":
                    text = event.get("delta") or ""
                    if isinstance(text, str) and text:
                        if reasoning_started_at is None:
                            reasoning_started_at = time.monotonic()
                        reasoning_parts.append(text)
                        if on_reasoning:
                            await on_reasoning(text, "summary")
                elif event_type == "response.output_item.added":
                    item = event.get("item") or {}
                    if item.get("type") == "function_call":
                        if not calls and request.on_tool_signal is not None:
                            request.on_tool_signal()
                        key = item.get("id") or item.get("call_id")
                        calls[str(key)] = {
                            "id": item.get("call_id") or str(key),
                            "name": item.get("name") or "",
                            "arguments": item.get("arguments"),
                        }
                    elif item.get("type") == "reasoning" and item.get("encrypted_content"):
                        provider_data["reasoning_encrypted_content"] = item["encrypted_content"]
                elif event_type == "response.function_call_arguments.delta":
                    if not calls and request.on_tool_signal is not None:
                        request.on_tool_signal()
                    key = str(event.get("item_id") or event.get("call_id"))
                    call = calls.setdefault(
                        key,
                        {
                            "id": event.get("call_id") or key,
                            "name": event.get("name") or "",
                            "arguments": None,
                        },
                    )
                    if (part := event.get("delta")) is not None:
                        call["arguments"] = (call["arguments"] or "") + (part or "")
                elif event_type == "response.output_item.done":
                    item = event.get("item") or {}
                    replay_items.extend(_responses_replay_items([item]))
                    if item.get("type") == "function_call":
                        if not calls and request.on_tool_signal is not None:
                            request.on_tool_signal()
                        key = str(item.get("id") or item.get("call_id"))
                        arguments = item.get("arguments")
                        previous = calls.get(key, {}).get("arguments")
                        calls[key] = {
                            "id": item.get("call_id") or key,
                            "name": item.get("name") or "",
                            "arguments": arguments or (previous if previous is not None else arguments),
                        }
                    elif item.get("type") == "reasoning" and item.get("encrypted_content"):
                        provider_data["reasoning_encrypted_content"] = item["encrypted_content"]
                elif event_type in {
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                }:
                    response_data = event.get("response") or {}
                    if event_type == "response.failed":
                        raise _failed_response_error(response_data, redact_errors=redact_errors)
                    incomplete_reason = (response_data.get("incomplete_details") or {}).get(
                        "reason"
                    )
                    if (
                        event_type == "response.incomplete"
                        and incomplete_reason != "max_output_tokens"
                    ):
                        raise ProviderError(
                            "Provider response incomplete", code="provider.invalidResponse"
                        )
                    usage = _normalize_usage(response_data.get("usage"))
                    if read_reported_usage is not None:
                        reported_usage = read_reported_usage(response_data) or reported_usage
                    finish_reason = _responses_finish_reason(response_data)
                    completed_replay = _responses_replay_items(response_data.get("output"))
                    if completed_replay:
                        replay_items = completed_replay
                    completed_summaries = [
                        _reasoning_summary(item)
                        for item in response_data.get("output") or []
                        if isinstance(item, dict) and item.get("type") == "reasoning"
                    ]
                    if any(completed_summaries):
                        reasoning_parts = ["\n\n".join(item for item in completed_summaries if item)]
                    break

            else:
                if codex:
                    raise ProviderError("Codex stream ended before a terminal event", code="provider.connectionInterrupted")

    final_content, tagged_reasoning = splitter.finish()
    if final_content != "".join(content_parts):
        content_parts = [final_content]
    tool_calls = [
        _tool_call(call["id"], call["name"], call["arguments"]) for call in calls.values()
    ]
    if replay_items:
        provider_data["responses_output_items"] = replay_items
        # Keep the phase and its place among reasoning items, never a copy of the message.
        if responses_websocket or (codex and tool_calls):
            messages = [item for item in replay_items if item.get("role") == "assistant"]
            phase = "commentary" if tool_calls else "final_answer"
            if (len(messages) == 1 and messages[0].get("phase") == phase
                    and messages[0]["content"] == [{"type": "output_text", "text": final_content}]):
                provider_data["responses_phase"] = phase
                position = replay_items.index(messages[0])
                if (responses_websocket and position + 1 < len(replay_items)
                        and replay_items[position + 1].get("type") == "reasoning"
                        and all(item.get("type") == "reasoning" for item in replay_items[:position])):
                    provider_data["responses_phase"] = {"phase": phase, "reasoningBefore": position}
    reasoning_text = "\n\n".join(
        item for item in ("".join(reasoning_parts), tagged_reasoning) if item.strip()
    )
    duration_ms = None
    if reasoning_started_at is not None:
        reasoning_finished_at = reasoning_finished_at or time.monotonic()
        duration_ms = round((reasoning_finished_at - reasoning_started_at) * 1000)
    return ProviderResult(
        content="".join(content_parts),
        tool_calls=tool_calls,
        provider_data=provider_data,
        usage=usage,
        reported_usage=reported_usage,
        finish_reason=finish_reason,
        reasoning=_public_reasoning(
            reasoning_text,
            kind="summary" if reasoning_parts else "content",
            usage=usage,
            observed_duration_ms=duration_ms,
        ),
    )

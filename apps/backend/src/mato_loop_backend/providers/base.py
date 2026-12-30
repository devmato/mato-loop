from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from mato_loop_backend.error_contract import safe_provider_error_code
from mato_loop_backend.media.processing import claimed_document_format
from mato_loop_backend.settings.models import ModelConfig, ReasoningEffort

if TYPE_CHECKING:
    from mato_loop_backend.providers.token_counting import ChatUsageSample
    from mato_loop_backend.providers.usage import UsageContext

DeltaCallback = Callable[[str], Awaitable[None]]
ReasoningDeltaCallback = Callable[[str, str], Awaitable[None]]

MAX_PROVIDER_IMAGES = 8
MAX_PROVIDER_IMAGE_BYTES = 20 * 1024 * 1024
MAX_CHAT_VISUAL_BYTES = 40 * 1024 * 1024
MAX_PROVIDER_AUDIO_BYTES = 25 * 1024 * 1024
MAX_PROVIDER_VIDEO_BYTES = 50 * 1024 * 1024
MAX_PROVIDER_MEDIA_INPUTS = 4
MAX_PROVIDER_PDF_PAGES = 100
AUDIO_SEGMENT_SECONDS = 120
PROVIDER_VIDEO_MIMES = {"video/mp4", "video/mpeg", "video/quicktime", "video/webm"}
MediaKind = Literal["image", "audio", "video", "pdf", "office"]
HOST_RUNTIME_CONTEXT = "_matoloopRuntimeContext"
PARALLEL_USER_TURN = "_host_parallel_user_turn"
CONFIGURATION_MARKER = "_host_configuration"
PROJECTED_CONTEXT_UPDATE = "_host_projected_context_update"
TOOL_DIAGNOSTIC = "_host_tool_diagnostic"

# Provider fields are untrusted; even a code or parameter can contain user text.
_DIAGNOSTIC_ERROR_FIELDS = {
    "type": "providerErrorType",
    "code": "providerErrorCode",
    "param": "providerErrorParam",
}
_DIAGNOSTIC_ERROR_PARAMS = {"input", "max_output_tokens", "messages", "model", "previous_response_id", "tools"}
_PROVIDER_ERROR_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9]{0,23}(?:[_.-][A-Za-z0-9]{1,24})*")
_SENSITIVE_ERROR_IDENTIFIER = re.compile(
    r"(?:^|[_.-])(?:sk|gh[pousr]|github[_.-]pat|bearer|password|secret|authorization|credential|"
    r"api[_.-]?key|(?:access|refresh)[_.-]?token)[_.-]"
    r"|^(?:AKIA|ASIA)[A-Z0-9]{16}$|^eyJ[A-Za-z0-9_-]*\.",
    re.IGNORECASE,
)


def _diagnostic_error_value(key: str, value: Any) -> str:
    if not isinstance(value, str):
        return "unrecognized"
    if key == "param":
        return value if value in _DIAGNOSTIC_ERROR_PARAMS else "unrecognized"
    if len(value) <= 64 and _PROVIDER_ERROR_IDENTIFIER.fullmatch(value) and not _SENSITIVE_ERROR_IDENTIFIER.search(value):
        return value
    return "unrecognized"


ArgumentStatus = Literal["missing", "empty", "invalid_json", "non_object", "parsed"]


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Host-only observation before adapter normalization; never sent to the provider.
    arguments_status: ArgumentStatus | None = field(default=None, compare=False)
    via_dispatch: bool = field(default=False, compare=False)
    dispatch_outer_reason: bool = field(default=False, compare=False)

    @property
    def effective_arguments_status(self) -> ArgumentStatus:
        if not isinstance(self.arguments, dict):
            return "non_object"
        return self.arguments_status or "parsed"


def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate provider field")
    return fields


def parse_provider_object(raw: str | bytes) -> dict[str, Any]:
    """Reject ambiguous fields at every nesting level before a transport can discard them."""
    try:
        value = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise ProviderError("Invalid provider JSON", code="provider.invalidResponse") from None
    if not isinstance(value, dict) or not value:
        raise ProviderError("Invalid provider object", code="provider.invalidResponse")
    return value


def parse_tool_arguments(value: Any) -> tuple[dict[str, Any], ArgumentStatus]:
    """Keep the repair signal, never malformed wire arguments or a synthetic parsed object."""
    if value is None:
        return {}, "missing"
    if isinstance(value, str):
        if not value:
            return {}, "empty"
        try:
            value = json.loads(value, object_pairs_hook=unique_fields)
        except (ValueError, RecursionError):
            return {}, "invalid_json"
    if not isinstance(value, dict):
        return {}, "non_object"
    try:
        # Reject non-finite numbers, including an overflowing JSON exponent,
        # before comparing calls or passing their arguments to JSONB.
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return {}, "invalid_json"
    return value, "parsed"


def parse_tool_call(call_id: Any, name: Any, arguments: Any) -> ToolCall:
    parsed, status = parse_tool_arguments(arguments)
    return ToolCall(call_id, name, parsed, status)


def reasoning_items(items: object, *, protected: bool = False) -> list[dict[str, Any]]:
    """Only encrypted reasoning is native state. Visible messages and calls have canonical sources."""
    reasoning = []
    for item in items if isinstance(items, list) else ():
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            continue
        encrypted = item.get("encrypted_content")
        if not isinstance(encrypted, str) or not encrypted.strip():
            continue
        entry: dict[str, Any] = {"type": "reasoning", "encrypted_content": encrypted, "summary": []}
        if isinstance(item.get("id"), str):
            entry["id"] = item["id"]
        if not protected and isinstance(item.get("summary"), list):
            entry["summary"] = [
                {"type": "summary_text", "text": part["text"]}
                for part in item["summary"] if isinstance(part, dict)
                and part.get("type") == "summary_text" and isinstance(part.get("text"), str)
            ]
        reasoning.append(entry)
    return reasoning


def same_tool_arguments(left: Any, right: Any) -> bool:
    # Ignore JSON whitespace and key order, but distinguish booleans from numbers.
    a, left_status = parse_tool_arguments(left)
    b, right_status = parse_tool_arguments(right)
    return (left_status == right_status == "parsed"
            and json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True))


@dataclass(slots=True)
class PublicReasoning:
    text: str
    kind: str = "content"
    status: str = "completed"
    reasoning_tokens: int | None = None
    observed_duration_ms: int | None = None


@dataclass(slots=True)
class ProviderMedia:
    message_index: int
    mime_type: str
    data_url: str | None = field(default=None, repr=False)
    status: str = "unavailable"
    modality: MediaKind = "image"
    data_base64: str | None = field(default=None, repr=False)
    format: str | None = None


@dataclass(slots=True)
class ProviderMediaInput:
    """Transient helper input. Documents use verified attachment references."""

    message_index: int
    data: bytes = field(repr=False)
    mime_type: str
    modality: Literal["image", "audio", "video"] = "image"


@dataclass(frozen=True, slots=True, kw_only=True)
class VideoGenerationRequest:
    prompt: str = field(repr=False)
    duration: int
    resolution: str
    aspect_ratio: str
    generate_audio: bool
    timeout: float
    first_frame: tuple[bytes, str] | None = field(default=None, repr=False)
    last_frame: tuple[bytes, str] | None = field(default=None, repr=False)


@dataclass(slots=True)
class ProviderMediaSelection:
    message_index: int
    attachment: dict[str, Any]


def replay_data(message: dict[str, Any], scope: dict | None) -> dict[str, Any]:
    """Native state belongs only to an assistant at the same authorized destination."""
    saved = message.get("provider_data")
    if scope and message.get("role") == "assistant" and isinstance(saved, dict) and saved.get("continuation_scope") == scope:
        return saved
    return {}


def tool_arguments_json(call: dict[str, Any]) -> str:
    return json.dumps(call.get("arguments", {}), ensure_ascii=True, sort_keys=True)


def _belongs_to_turn(message: dict) -> bool:
    return not message.get(HOST_RUNTIME_CONTEXT) and not message.get(PARALLEL_USER_TURN)


def latest_user_message_index(messages: list[dict[str, Any]]) -> int:
    return next((index for index in range(len(messages) - 1, -1, -1)
                 if messages[index].get("role") == "user" and _belongs_to_turn(messages[index])), -1)


def ends_with_user_turn(messages: list[dict[str, Any]]) -> bool:
    last = next((message for message in reversed(messages) if _belongs_to_turn(message)), None)
    return last is not None and last.get("role") == "user"


def native_attachment_kind(
    kind: str, mime_type: str, size_bytes: int, duration_ms: int | None = None,
) -> MediaKind | None:
    """Only a complete input that fits one provider part can bypass analysis."""
    if type(size_bytes) is not int or size_bytes <= 0:
        return None
    if kind == "image" and size_bytes <= MAX_PROVIDER_IMAGE_BYTES:
        return "image"
    if kind == "document" and size_bytes <= MAX_PROVIDER_IMAGE_BYTES:
        if fmt := claimed_document_format(mime_type, ""):
            return "pdf" if fmt == "pdf" else "office"
    if kind == "audio" and size_bytes <= MAX_PROVIDER_AUDIO_BYTES and (
        type(duration_ms) is int and 0 < duration_ms <= AUDIO_SEGMENT_SECONDS * 1000
    ):
        return "audio"
    if kind == "video" and size_bytes <= MAX_PROVIDER_VIDEO_BYTES and mime_type in PROVIDER_VIDEO_MIMES:
        return "video"
    return None


def eligible_modality(item: dict, modalities: frozenset[str]) -> MediaKind | None:
    if item.get("media_evicted") or (item.get("has_audio") and "audio" not in modalities):
        return None
    kind = native_attachment_kind(
        item.get("kind"), item.get("mime_type"), item.get("size_bytes"), item.get("duration_ms"),
    )
    return kind if kind in modalities else None


def chat_media_limit(model: ModelConfig) -> int:
    """Use stable capacity, not the remaining space in a growing conversation."""
    capacity = min(model.context_window_tokens, model.discovered_max_prompt_tokens or model.context_window_tokens)
    if capacity <= 32_000:
        return 8
    if capacity <= 128_000:
        return 16
    if capacity <= 256_000:
        return 32
    return 64


def select_provider_media(
    messages: list[dict[str, Any]],
    *,
    modalities: frozenset[str] = frozenset({"image"}),
    allowed_categories: frozenset[str] | None = None,
    max_items: int = MAX_PROVIDER_IMAGES,
    max_bytes: int = MAX_PROVIDER_VIDEO_BYTES,
    max_visual_bytes: int = MAX_PROVIDER_IMAGE_BYTES,
    evicted: set[str] | None = None,
    active_run_id: str | None = None,
) -> list[ProviderMediaSelection]:
    """Admit each upload or tool exchange as a batch, independent of message text."""
    latest_user = latest_user_message_index(messages)
    batches: dict[int, list[ProviderMediaSelection]] = {}
    exchange = None
    for index, message in enumerate(messages):
        role = message.get("role")
        if role in {"user", "assistant"}:
            exchange = index if message.get("tool_calls") else None
        if role not in {"user", "tool"}:
            continue
        batch = exchange if role == "tool" and exchange is not None else index
        for item in message.get("attachments") or ():
            if not isinstance(item, dict) or not eligible_modality(item, modalities):
                continue
            if item["size_bytes"] > max_bytes:
                continue
            if allowed_categories is not None and item.get("category") not in allowed_categories:
                continue
            if index < latest_user and (type(item.get("file_revision")) is not int or item["file_revision"] <= 0):
                # A continuation can follow a tool result before the run publishes its files.
                if not (role == "tool" and active_run_id and item.get("run_id") == active_run_id
                        and item.get("file_revision") is None):
                    continue
            batches.setdefault(batch, []).append(ProviderMediaSelection(index, item))

    active: list[ProviderMediaSelection] = []

    def fits(items) -> bool:
        visual = [i.attachment for i in items if i.attachment["kind"] in {"image", "document"}]
        return (
            len(items) <= max_items
            and sum(i.attachment["size_bytes"] for i in items) <= max_bytes
            and sum(i["size_bytes"] for i in visual) <= max_visual_bytes
            and sum(i.get("page_count", 1) for i in visual) <= MAX_PROVIDER_PDF_PAGES
            and sum(i.attachment["kind"] != "image" for i in items) <= MAX_PROVIDER_MEDIA_INPUTS
        )

    def retire(items) -> None:
        if evicted is not None:
            evicted.update(item.attachment["id"] for item in items)

    for batch in batches.values():
        admitted = []
        for item in batch:
            if fits([*admitted, item]):
                admitted.append(item)
            else:
                retire([item])
        if admitted and not fits([*active, *admitted]):
            drop = (len(active) + 1) // 2
            while not fits([*active[drop:], *admitted]):
                drop += 1
            retire(active[:drop])
            del active[:drop]
        active.extend(admitted)

    return active


@dataclass(slots=True, repr=False)
class ProviderTurnState:
    binding: tuple[str | None, ...] | None = None
    routing_token: str | None = None
    chat_usage: ChatUsageSample | None = None


@dataclass(slots=True)
class ProviderRequest:
    model: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = field(default_factory=list)
    tool_choice: Literal["auto", "required", "none"] = "auto"
    stream: bool = True
    include_usage: bool = False
    supports_parallel_tool_calls: bool = False
    max_output_tokens: int | None = None
    temperature: float | None = None
    timeout: float = 300
    reasoning_summary: bool = False
    reasoning_effort: ReasoningEffort | None = None
    enable_thinking: bool | None = None
    prompt_cache_key: str | None = None
    service_tier: str | None = None
    continuation_scope: dict[str, str | None] = field(default_factory=dict)
    media: list[ProviderMedia] = field(default_factory=list)
    configuration_updates: dict[int, tuple[str, ...]] = field(default_factory=dict)
    reasoning_configuration: dict[str, Any] | None = None
    responses_reasoning_rejected: bool = False
    turn_state: ProviderTurnState | None = field(default=None, repr=False, compare=False)
    observe_body: Callable[[dict[str, Any]], Awaitable[None]] | None = field(default=None, repr=False, compare=False)
    transport_diagnostic: dict | None = field(default=None, repr=False, compare=False)
    responses_websocket_attempt: bool = field(default=False, init=False, repr=False, compare=False)
    on_tool_signal: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    usage_context: UsageContext | None = field(default=None, repr=False, compare=False)
    user_initiated: bool = False
    copilot_websocket: bool = False
    anthropic_system_updates: bool = False

    def begin_http_diagnostic(self) -> dict | None:
        diagnostic = self.transport_diagnostic
        if diagnostic is not None:
            diagnostic.update(transport="http", stage="request", reused=False, inputMode="full", receivedEvent=False)
        return diagnostic


@dataclass(frozen=True, slots=True)
class ReportedUsage:
    nano_units: int
    unit: str


ReportedUsageReader = Callable[[Mapping[str, Any]], ReportedUsage | None]


@dataclass(slots=True)
class ProviderResult:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider_data: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    finish_reason: str | None = None
    reasoning: PublicReasoning | None = None
    cache_diagnostic: dict[str, Any] = field(default_factory=dict, repr=False)
    reported_usage: ReportedUsage | None = None
    reference_receipts: tuple[str, ...] = field(default=(), repr=False)

    def validate_tool_calls(self) -> ProviderResult:
        """Validate one provider batch, not call IDs from earlier rounds."""
        if not isinstance(self.tool_calls, list):
            raise ProviderError("Invalid provider tool batch", code="provider.invalidResponse")
        if self.tool_calls and self.finish_reason not in (None, "stop", "end_turn", "tool_calls", "tool_use", "function_call", "length"):
            raise ProviderError("Unfinished provider tool batch", code="provider.invalidResponse")
        seen: set[str] = set()
        for call in self.tool_calls:
            if (not isinstance(call, ToolCall)
                    or not all(isinstance(value, str) and value.isprintable() and re.fullmatch(r"\S+", value)
                               for value in (call.id, call.name))
                    or len(call.id) > 200 or call.id in seen):
                raise ProviderError("Invalid provider tool identity", code="provider.invalidResponse")
            seen.add(call.id)
            if call.arguments_status in ("missing", "empty", "non_object", "invalid_json"):
                call.arguments = {}
            elif call.arguments_status not in (None, "parsed") or not isinstance(call.arguments, dict):
                raise ProviderError("Invalid provider tool arguments", code="provider.invalidResponse")
        return self


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        retry_after: float | None = None,
        params: dict[str, Any] | None = None,
        provider_error: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after
        self.params = params
        self.provider_error_diagnostic = {
            target: _diagnostic_error_value(key, value)
            for key, target in _DIAGNOSTIC_ERROR_FIELDS.items()
            if provider_error is not None and (value := provider_error.get(key)) is not None
        }

    @property
    def public_code(self) -> str:
        return safe_provider_error_code(self.code, self.status_code)


class VideoPending(ProviderError):
    """The caller can resume this task without creating another one."""

    def __init__(self, task_id: str, *, code: str = "provider.timeout") -> None:
        super().__init__("Video task can be resumed", code=code)
        self.task_id = task_id

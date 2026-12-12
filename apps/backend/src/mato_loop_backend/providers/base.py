from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from mato_loop_backend.error_contract import safe_provider_error_code
from mato_loop_backend.settings.models import ReasoningEffort

if TYPE_CHECKING:
    from mato_loop_backend.providers.token_counting import ChatUsageSample
    from mato_loop_backend.providers.usage import UsageContext

DeltaCallback = Callable[[str], Awaitable[None]]
ReasoningDeltaCallback = Callable[[str, str], Awaitable[None]]

MAX_PROVIDER_IMAGES = 8
MAX_PROVIDER_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PROVIDER_AUDIO_BYTES = 25 * 1024 * 1024
MAX_PROVIDER_VIDEO_BYTES = 50 * 1024 * 1024
MAX_PROVIDER_MEDIA_INPUTS = 4
HOST_RUNTIME_CONTEXT = "_matoloopRuntimeContext"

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


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Host-only observation before adapter normalization; never sent to the provider.
    arguments_status: Literal["missing", "empty", "invalid_json", "non_object", "parsed"] | None = field(
        default=None, compare=False,
    )
    via_dispatch: bool = field(default=False, compare=False)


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
    modality: Literal["image", "audio", "video"] = "image"
    data_base64: str | None = field(default=None, repr=False)
    format: str | None = None


@dataclass(slots=True)
class ProviderImageInput:
    message_index: int
    data: bytes = field(repr=False)
    trust_level: Literal["public", "private"]
    mime_type: str = "image/jpeg"
    filename: str | None = None


@dataclass(slots=True)
class ProviderMediaInput:
    message_index: int
    data: bytes = field(repr=False)
    mime_type: str
    trust_level: Literal["public", "private"]
    modality: Literal["audio", "video"]


@dataclass(slots=True)
class ProviderImageSelection:
    message_index: int
    attachment: dict[str, Any]
    allow_raw: bool


def _references_value(
    text: str, value: str, *, boundary_characters: str | None = None
) -> bool:
    if not value:
        return False
    if boundary_characters is None:
        return value in text
    return (
        re.search(
            rf"(?<![{boundary_characters}]){re.escape(value)}(?![{boundary_characters}])",
            text,
        )
        is not None
    )


def latest_user_message_index(messages: list[dict[str, Any]]) -> int:
    return next((index for index in range(len(messages) - 1, -1, -1)
                 if messages[index].get("role") == "user" and not messages[index].get(HOST_RUNTIME_CONTEXT)), -1)


def ends_with_user_turn(messages: list[dict[str, Any]]) -> bool:
    last = next((message for message in reversed(messages) if not message.get(HOST_RUNTIME_CONTEXT)), None)
    return last is not None and last.get("role") == "user"


def select_provider_images(
    messages: list[dict[str, Any]],
    *,
    target_trust_level: str,
    required_image_ids: tuple[str, ...] = (),
    allowed_categories: frozenset[str] | None = None,
    max_images: int = MAX_PROVIDER_IMAGES,
    max_bytes: int = MAX_PROVIDER_IMAGE_BYTES,
) -> list[ProviderImageSelection]:
    references: list[tuple[int, int, dict[str, Any]]] = []
    for message_index, message in enumerate(messages):
        for attachment_index, attachment in enumerate(message.get("attachments") or []):
            if (
                isinstance(attachment, dict)
                and attachment.get("kind") == "image"
                and (
                    allowed_categories is None
                    or attachment.get("category") in allowed_categories
                )
            ):
                references.append((message_index, attachment_index, attachment))
    if not references:
        return []

    latest_user_index = latest_user_message_index(messages)
    reference_texts = [
        (index, str(message.get("content") or "")[message.get("image_reference_offset", 0):])
        for index, message in enumerate(messages)
        if index == latest_user_index
        or (index > latest_user_index and message.get("role") == "tool")
    ]
    filename_counts: dict[str, int] = {}
    for _message_index, _attachment_index, attachment in references:
        filename = attachment.get("filename")
        if isinstance(filename, str) and filename:
            filename_counts[filename] = filename_counts.get(filename, 0) + 1

    required_order = {
        attachment_id: order for order, attachment_id in enumerate(required_image_ids)
    }
    # Context fitting widens both limits to measure pressure before batching.
    batch_uploads = max_images <= MAX_PROVIDER_IMAGES or max_bytes <= MAX_PROVIDER_IMAGE_BYTES
    uploads_by_turn: dict[int, list[int]] = {}
    candidates: list[tuple[int, int, int, int, dict[str, Any]]] = []
    for message_index, attachment_index, attachment in references:
        size_bytes = attachment.get("size_bytes")
        if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or not 0 < size_bytes <= max_bytes:
            continue
        message_role = messages[message_index].get("role")
        source_role = str(attachment.get("source_role") or message_role or "")
        compacted = bool(attachment.get("historical"))
        historical = compacted or message_index < latest_user_index
        source_order = attachment.get("source_order")
        if not isinstance(source_order, int) or isinstance(source_order, bool):
            source_order = message_index
        attachment_id = attachment.get("id")
        persisted_upload = (
            source_role == "user" and attachment.get("category") == "user_upload"
            and type(attachment.get("file_revision")) is int and attachment["file_revision"] > 0
        )
        placed_upload = persisted_upload and message_role == "user" and not compacted
        # Compacted metadata anchors the batch boundary but does not permit replay.
        if batch_uploads and persisted_upload and (compacted or (placed_upload and message_index <= latest_user_index)):
            uploads_by_turn.setdefault(source_order, []).append(size_bytes)
        if isinstance(attachment_id, str) and attachment_id in required_order:
            candidates.append(
                (-1, required_order[attachment_id], message_index, source_order, attachment)
            )
            continue
        if not historical and source_role == "user" and message_index == latest_user_index:
            candidates.append((0, attachment_index, message_index, source_order, attachment))
            continue
        if not historical and source_role == "tool" and message_index > latest_user_index:
            candidates.append((1, -source_order, message_index, source_order, attachment))
            continue
        if placed_upload and message_index < latest_user_index:
            priority = source_order if batch_uploads else -source_order
            candidates.append((3, priority, message_index, source_order, attachment))
            continue

        file_path = attachment.get("file_path")
        filename = attachment.get("filename")
        # Keep the first surviving reference in this turn. A later tool result
        # mentioning the same file must not move media in the retained prefix.
        reference_index = next((
            index
            for index, text in reference_texts
            if (
                isinstance(attachment_id, str)
                and _references_value(text, attachment_id, boundary_characters=r"\w-")
            )
            or (
                isinstance(file_path, str)
                and _references_value(text, file_path, boundary_characters=r"\w./-")
            )
            or (
                isinstance(filename, str)
                and filename_counts.get(filename) == 1
                and _references_value(text, filename, boundary_characters=r"\w.-")
            )
        ), None)
        if reference_index is not None:
            candidates.append((2, -source_order, reference_index, source_order, attachment))

    # Roll before the whole upload turn so a text follow-up keeps its images.
    batch_start = None
    batch_count = batch_bytes = 0
    for source_order, sizes in sorted(uploads_by_turn.items()):
        turn_count = turn_bytes = 0
        for size in sizes:
            if turn_count < max_images and turn_bytes + size <= max_bytes:
                turn_count += 1
                turn_bytes += size
        if batch_count + turn_count > max_images or batch_bytes + turn_bytes > max_bytes:
            batch_start = source_order
            batch_count = batch_bytes = 0
        batch_count += turn_count
        batch_bytes += turn_bytes

    candidates.sort(key=lambda item: (item[0], item[1]))
    selected: list[tuple[int, int, int, ProviderImageSelection]] = []
    selected_bytes = 0
    for group, _priority, message_index, source_order, attachment in candidates:
        if len(selected) >= max_images:
            break
        if group == 3 and batch_start is not None and source_order < batch_start:
            continue
        size_bytes = attachment["size_bytes"]
        if selected_bytes + size_bytes > max_bytes:
            continue
        selected_bytes += size_bytes
        selected.append(
            (
                group,
                message_index,
                source_order,
                ProviderImageSelection(message_index, attachment, True),
            )
        )

    selected.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in selected]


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
    configuration_updates: dict[int, str] = field(default_factory=dict)
    reasoning_configuration: dict[str, Any] | None = None
    responses_reasoning_rejected: bool = False
    turn_state: ProviderTurnState | None = field(default=None, repr=False, compare=False)
    observe_body: Callable | None = field(default=None, repr=False, compare=False)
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

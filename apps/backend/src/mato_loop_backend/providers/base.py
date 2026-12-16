from __future__ import annotations

import json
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


def replay_data(message: dict[str, Any], scope: dict | None) -> dict[str, Any]:
    """Native state belongs only to an assistant at the same authorized destination."""
    saved = message.get("provider_data")
    if scope and message.get("role") == "assistant" and isinstance(saved, dict) and saved.get("continuation_scope") == scope:
        return saved
    return {}


def tool_arguments_json(call: dict[str, Any]) -> str:
    return json.dumps(call.get("arguments") or {}, ensure_ascii=True, sort_keys=True)


def latest_user_message_index(messages: list[dict[str, Any]]) -> int:
    return next((index for index in range(len(messages) - 1, -1, -1)
                 if messages[index].get("role") == "user" and not messages[index].get(HOST_RUNTIME_CONTEXT)), -1)


def ends_with_user_turn(messages: list[dict[str, Any]]) -> bool:
    last = next((message for message in reversed(messages) if not message.get(HOST_RUNTIME_CONTEXT)), None)
    return last is not None and last.get("role") == "user"


def select_provider_images(
    messages: list[dict[str, Any]],
    *,
    allowed_categories: frozenset[str] | None = None,
    max_images: int = MAX_PROVIDER_IMAGES,
    max_bytes: int = MAX_PROVIDER_IMAGE_BYTES,
    evicted: set[str] | None = None,
    active_run_id: str | None = None,
) -> list[ProviderImageSelection]:
    """Admit each upload or tool exchange as a batch, independent of message text."""
    latest_user = latest_user_message_index(messages)
    batches: dict[int, list[ProviderImageSelection]] = {}
    exchange = None
    for index, message in enumerate(messages):
        role = message.get("role")
        if role in {"user", "assistant"}:
            exchange = index if message.get("tool_calls") else None
        if role not in {"user", "tool"}:
            continue
        batch = exchange if role == "tool" and exchange is not None else index
        for image in message.get("attachments") or ():
            if not isinstance(image, dict) or image.get("kind") != "image" or image.get("media_evicted"):
                continue
            if allowed_categories is not None and image.get("category") not in allowed_categories:
                continue
            if index < latest_user and (type(image.get("file_revision")) is not int or image["file_revision"] <= 0):
                # A continuation can follow a tool result before the run publishes its files.
                if not (role == "tool" and active_run_id and image.get("run_id") == active_run_id
                        and image.get("file_revision") is None):
                    continue
            batches.setdefault(batch, []).append(ProviderImageSelection(index, image))

    active: list[ProviderImageSelection] = []

    def fits(items) -> bool:
        return len(items) <= max_images and sum(item.attachment["size_bytes"] for item in items) <= max_bytes

    def retire(items) -> None:
        if evicted is not None:
            evicted.update(item.attachment["id"] for item in items)

    for batch in batches.values():
        admitted = []
        for item in batch:
            size = item.attachment.get("size_bytes")
            if type(size) is not int or not 0 < size <= max_bytes:
                continue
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

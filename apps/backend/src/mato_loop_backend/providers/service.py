from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import cached_property
from io import BytesIO
from itertools import batched, groupby, islice
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.media.attachments import (
    AttachmentError,
    AttachmentService,
    ValidatedImage,
    latest_media_references,
    validate_image,
)
from mato_loop_backend.media.audio_processing import split_wav_audio
from mato_loop_backend.media.processing import (
    AttachmentProcessingLimits,
    claimed_audio_format,
    claimed_document_format,
    process_attachment,
    signed_document_format,
)
from mato_loop_backend.models import Credential
from mato_loop_backend.privacy import (
    ProtectionCache,
    PseudonymizationError,
    RequestPseudonymizer,
    StreamingPseudonymRestorer,
    UnresolvedPrivacyPlaceholder,
)
from mato_loop_backend.providers import anthropic, lemonade, openai_compatible
from mato_loop_backend.providers.adapters import (
    PROVIDER_ADAPTERS,
    AdapterRuntime,
    ApiType,
    ProviderAdapter,
    native_modalities,
)
from mato_loop_backend.providers.base import (
    AUDIO_SEGMENT_SECONDS,
    CONFIGURATION_MARKER,
    MAX_PROVIDER_AUDIO_BYTES,
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_IMAGES,
    MAX_PROVIDER_MEDIA_INPUTS,
    MAX_PROVIDER_VIDEO_BYTES,
    PROVIDER_VIDEO_MIMES,
    ProviderError,
    ProviderMedia,
    ProviderMediaInput,
    ProviderMediaSelection,
    ProviderRequest,
    ProviderResult,
    ProviderTurnState,
    ReasoningDeltaCallback,
    ReportedUsage,
    chat_media_limit,
    eligible_modality,
    ends_with_user_turn,
    reasoning_items,
    replay_data,
    select_provider_media,
    tool_arguments_json,
    unique_fields,
)
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.codex.auth import codex_headers, refresh_codex_credential
from mato_loop_backend.providers.minimax.models import M4_MAX_OUTPUT, M4_MODELS, is_minimax
from mato_loop_backend.providers.openai_compatible import (
    DiscoveredModel,
    _chat_body,
    _responses_body,
    chat_completions,
    responses_api,
)
from mato_loop_backend.providers.output_budget import (
    ESTIMATION_POLICY,
    InputLengths,
    allocate_output_tokens,
    document_input_tokens,
    estimate_request_input_tokens,
    generation_reserve,
    guarded_input_tokens,
    output_token_limit,
)
from mato_loop_backend.providers.reasoning import configured_reasoning_profile
from mato_loop_backend.providers.responses_socket import RetryOverHttp, RetrySocketOnce
from mato_loop_backend.providers.token_counting import (
    ChatUsageSample,
    UsageHistory,
    chat_token_count_payload,
    count_chat_tokens,
)
from mato_loop_backend.providers.usage import UsageContext, finish_attempt, start_attempt
from mato_loop_backend.security import load_credential, read_credential
from mato_loop_backend.settings.models import (
    AgentRuntimeSettings,
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ReasoningEffort,
    TrustLevel,
    effective_model_pseudonymization,
    effective_model_trust,
)
from mato_loop_backend.settings.store import SettingsStore

logger = logging.getLogger(__name__)

PSEUDONYMIZATION_WARNING_CODE = "privacy.placeholderRestorationIncomplete"
_UNKNOWN_MARKER_REPLACEMENT = "[...]"

_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_RETRY_DELAYS = (2.0, 5.0)
_rejected_responses_reasoning: OrderedDict[tuple, None] = OrderedDict()
_REFERENCE_KEY = secrets.token_bytes(32)
_MODEL_IMAGE_MAX_EDGE = 2048
_MODEL_IMAGE_MAX_BYTES = 5 * 1024 * 1024
_AUDIO_FORMATS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


async def _provider_credential(db: AsyncSession, provider: LlmProviderConfig) -> Credential | None:
    if provider.credential_id is None:
        return None
    credential = await load_credential(db, provider.credential_id, owner_id=provider.owner_id, populate_existing=True)
    if credential is None:
        # A stale provider snapshot must not turn a replaced key into anonymous access.
        raise ProviderError("Missing provider credential", code="provider.notConnected")
    kind = getattr(credential, "kind", None)
    if ((kind == "anthropic-api-key" and provider.adapter_type != "anthropic")
            or (provider.adapter_type == "openai-compatible" and provider.config.get("api_type") == "messages"
                and kind != "openai-compatible-api-key")):
        raise ProviderError("Mismatched provider credential", code="provider.notConnected")
    return credential


def _api_key_payload(credential: Credential | None) -> dict[str, Any]:
    if credential is None:
        return {}
    payload = read_credential(credential)
    if not payload.get("api_key"):
        raise ProviderError("Invalid provider credential", code="provider.notConnected")
    return payload


def _adapter_runtime() -> AdapterRuntime:
    return AdapterRuntime(
        read_credential=_api_key_payload,
        refresh_codex_credential=refresh_codex_credential,
        codex_headers=codex_headers,
        discover_openai=openai_compatible.discover_models,
        discover_codex=codex_oauth.discover_models,
        discover_lemonade=lemonade.discover_models,
        chat_completions=chat_completions,
        responses_api=responses_api,
    )


def _pseudonymization_provider_error(exc: PseudonymizationError) -> ProviderError:
    return ProviderError("Local pseudonymization failed", code=str(exc))


class UnresolvedToolPlaceholder(ProviderError):
    def __init__(self, *, call_number: int, reason: str) -> None:
        super().__init__("A tool argument has an unresolved privacy placeholder", code="privacy.pseudonymizationFailed")
        self.provider_error_diagnostic.update(toolCallNumber=call_number, placeholderReason=reason)


def _temperature_option(config: dict[str, Any]) -> float | None:
    value = config.get("temperature")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _is_llamacpp_model(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    metadata = model.discovery_metadata
    return (
        provider.adapter_type == "openai-compatible"
        and str(metadata.get("owned_by") or "").casefold() == "llamacpp"
    ) or (
        provider.adapter_type == "lemonade"
        and str(metadata.get("recipe") or "").casefold() == "llamacpp"
    )


def _project_provider_tools(
    provider: LlmProviderConfig,
    model: ModelConfig,
    tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not _is_llamacpp_model(provider, model):
        return tools

    # llama.cpp expands finite bounds into grammar repetitions with a hard complexity limit.
    def project(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: project(item)
                for key, item in value.items()
                if key not in {"maxLength", "maxItems"}
            }
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    return [project(tool) for tool in tools]


@dataclass(slots=True, repr=False)
class _PreparedTools:
    key: tuple[ApiType, bool, bool, str]
    source: list[dict]
    projected: list[dict]
    lengths: InputLengths = field(default_factory=InputLengths)


@dataclass(slots=True, repr=False)
class PreparationCache:
    """One run's independent preparation work. No requests, replay or restoration state."""

    _tools: _PreparedTools | None = None
    _tool_text: dict[tuple, str | bool] = field(default_factory=dict)
    _characters: int = 0

    def tool_text(
        self, content: str, provenance: str, omitted: bool, render: Callable[[], str], *, protected: bool,
    ) -> str:
        # Bind the actual post-browser text, ordered provenance and live omission
        # decision. Only unprotected requests may retain a rewritten string.
        key = (protected, hashlib.sha256(content.encode("utf-8", "surrogatepass")).digest(),
               hashlib.sha256(provenance.encode("utf-8", "surrogatepass")).digest() if provenance else None, omitted)

        def append_provenance() -> str:
            return content[:-1] + ("," if len(content) > 2 else "") + provenance[1:]

        saved = self._tool_text.get(key)
        if isinstance(saved, str):
            return saved
        if saved is not None:
            return append_provenance() if saved else content
        result = render()
        if len(self._tool_text) < 1024:
            if result == content:
                self._tool_text[key] = False
            elif not protected and self._characters + len(result) <= 2_000_000:
                self._tool_text[key] = result
                self._characters += len(result)
            elif provenance and not omitted and result == append_provenance():
                # Only use a splice proven byte-identical to the normal renderer
                # for this exact input. Never trust a field supplied by the tool.
                self._tool_text[key] = True
        return result

    def _project(
        self, provider: LlmProviderConfig, model: ModelConfig, tools: list[dict], api_type: ApiType,
    ) -> _PreparedTools:
        # Schema encoding depends only on the API, llama.cpp stripping and ordered
        # declarations. Check the actual values even if the caller reused a list.
        key = (api_type, provider.adapter_type == "anthropic", _is_llamacpp_model(provider, model),
               json.dumps(tools, ensure_ascii=False, separators=(",", ":")))
        if self._tools is None or self._tools.key != key:
            source = deepcopy(tools)
            self._tools = _PreparedTools(key, source, _project_provider_tools(provider, model, source))
        return self._tools


def normalize_provider_image(data: bytes, validated: ValidatedImage) -> tuple[bytes, str]:
    if (
        validated.size_bytes <= _MODEL_IMAGE_MAX_BYTES
        and validated.width <= _MODEL_IMAGE_MAX_EDGE
        and validated.height <= _MODEL_IMAGE_MAX_EDGE
    ):
        return data, validated.mime_type
    try:
        with Image.open(BytesIO(data)) as source:
            resized = ImageOps.exif_transpose(source)
            resized.thumbnail(
                (_MODEL_IMAGE_MAX_EDGE, _MODEL_IMAGE_MAX_EDGE), Image.Resampling.LANCZOS
            )
            rgba = resized.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        while True:
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=85, optimize=True)
            normalized = buffer.getvalue()
            if len(normalized) <= _MODEL_IMAGE_MAX_BYTES:
                return normalized, "image/jpeg"
            next_size = tuple(max(1, dimension * 3 // 4) for dimension in image.size)
            if next_size == image.size:
                raise AttachmentError("attachment.tooLarge")
            image = image.resize(next_size, Image.Resampling.LANCZOS)
    except (OSError, SyntaxError, ValueError) as exc:
        raise AttachmentError("attachment.invalidImage") from exc


def _media_source(attachment: dict[str, Any]) -> SimpleNamespace:
    revision = attachment.get("file_revision")
    run_id = attachment.get("run_id")
    if (
        not all(isinstance(attachment.get(key), str) for key in ("session_id", "file_root_id", "file_id", "sha256"))
        or len(attachment["sha256"]) != 64
        or (run_id is not None and not isinstance(run_id, str))
        or not ((type(revision) is int and revision > 0) or (revision is None and run_id))
    ):
        raise AttachmentError("attachment.notFound")
    session_id = UUID(attachment["session_id"])
    return SimpleNamespace(
        session_id=session_id, file_root_id=UUID(attachment["file_root_id"]),
        file_id=UUID(attachment["file_id"]), file_revision=revision,
        run_id=UUID(run_id) if run_id else None,
        size_bytes=attachment["size_bytes"], sha256=attachment["sha256"],
    )


def _read_media_sources(attachments: list[dict]) -> list[bytes | None]:
    sources = []
    for attachment in attachments:
        try:
            sources.append(_media_source(attachment))
        except (AttachmentError, ValueError):
            sources.append(None)
    return AttachmentService().read_current_sources(sources)


def _encode_media(item: ProviderMedia, data: bytes) -> int:
    if item.modality == "image":
        data, item.mime_type = normalize_provider_image(data, validate_image(data, item.mime_type))
    elif item.modality in {"pdf", "office"}:
        item.format = claimed_document_format(item.mime_type, "")
        if not item.format or signed_document_format(data) != item.format:
            raise AttachmentError("attachment.invalidDocument")
    encoded = base64.b64encode(data).decode("ascii")
    if item.modality in {"image", "video"}:
        item.data_url = f"data:{item.mime_type};base64,{encoded}"
    else:
        item.data_base64 = encoded
        if item.modality == "audio":
            item.format = _AUDIO_FORMATS[item.mime_type]
    item.status = "ready"
    return len(data)


ImageEncodings = dict[tuple[str, str], tuple[str, str]]


def _materialize_media(batch: tuple[tuple[ProviderMedia, dict], ...], images: ImageEncodings) -> None:
    eligible = [(part, ref) for part, ref in batch
                if (part.modality != "image" or part.mime_type in _IMAGE_MIME_TYPES)
                and (part.modality != "audio" or claimed_audio_format(part.mime_type, ""))]
    if not eligible:
        return
    sources = _read_media_sources([ref for _, ref in eligible])
    for (part, ref), data in zip(eligible, sources, strict=True):
        if data is None:
            continue
        try:
            # Only reuse a transformation after verifying the source again.
            if part.modality == "image" and (encoded := images.get((ref.get("sha256"), part.mime_type))):
                part.mime_type, part.data_url = encoded
                part.status = "ready"
            else:
                _encode_attachment(part, ref, data)
        except (AttachmentError, OSError, ValueError):
            pass  # Keep the unavailable part at its original position.


def _encode_attachment(item: ProviderMedia, attachment: dict[str, Any], data: bytes) -> None:
    if item.modality == "audio":
        processed = process_attachment(
            data, kind="audio", mime_type=item.mime_type, filename=attachment.get("filename") or "",
            limits=AttachmentProcessingLimits(
                max_media_bytes=MAX_PROVIDER_AUDIO_BYTES, max_audio_duration_seconds=AUDIO_SEGMENT_SECONDS,
            ),
        )
        if processed is None:
            return
        segments = split_wav_audio(processed.derived_files.get("audio.wav", data))
        # A selected attachment represents the complete clip, never a truncated first part.
        if len(segments) != 1 or len(segments[0].data) > MAX_PROVIDER_AUDIO_BYTES:
            return
        item.mime_type = "audio/wav"
        data = segments[0].data
    _encode_media(item, data)


async def _provider_projection(
    messages: list[dict[str, Any]],
    *,
    modalities: frozenset[str],
    max_items: int = MAX_PROVIDER_IMAGES,
    media_inputs: list[ProviderMediaInput] | None = None,
    selected_media: list[ProviderMediaSelection] | None = None,
    document_tokens: dict[str, int] | None = None,
    characters_per_token: float = 4.0,
    preparation_cache: PreparationCache | None = None,
    image_encodings: ImageEncodings | None = None,
    protected: bool = True,
    retained: list[dict] | None = None,
    live_refs: frozenset[str] = frozenset(),
    reference_rows: dict | None = None,
) -> tuple[list[dict[str, Any]], list[ProviderMedia]]:
    selected = selected_media
    if selected is None:
        # Text-only calls still need the source positions for their image metadata notices.
        selected = select_provider_media(
            latest_media_references(messages), modalities=modalities or frozenset({"image"}),
        )
    from mato_loop_backend.agent.context import ContextManager

    direct = media_inputs or []
    projected_messages = await asyncio.to_thread(
        ContextManager.render_provider_messages,
        messages, selected=selected, modalities=modalities, direct=direct,
        preparation_cache=preparation_cache, protected=protected, retained=retained, live_refs=live_refs,
        reference_rows=reference_rows,
    )
    if "image" not in modalities:
        direct = [item for item in direct if item.modality != "image"]

    if any(item.modality not in modalities for item in direct):
        raise ProviderError(
            "Model and transport do not support the native media input",
            code="provider.modelCapabilityUnavailable",
        )
    pending = []
    for item in selected:
        attachment = item.attachment
        modality = eligible_modality(attachment, modalities)
        if modality is None:
            continue
        if type(item.message_index) is not int or not 0 <= item.message_index < len(messages):
            raise ProviderError("Invalid media message index", code="provider.configurationInvalid")
        part = ProviderMedia(item.message_index, str(attachment.get("mime_type") or modality), modality=modality)
        pending.append((part, attachment))

    image_count = sum(part.modality == "image" for part, _ in pending) + sum(
        item.modality == "image" for item in direct
    )
    if image_count > max_items:
        raise ProviderError(
            "Too many combined image inputs",
            code="provider.imageLimitExceeded",
            params={"maxImages": max_items},
        )
    count = len(pending) + len(direct)
    if count > max_items or count - image_count > MAX_PROVIDER_MEDIA_INPUTS:
        raise ProviderError("Too many media inputs", code="provider.modelCapabilityUnavailable")
    direct_media = []
    if direct:
        direct_media = await asyncio.to_thread(
            _direct_provider_media, direct, message_count=len(messages),
            visual_bytes=sum(ref["size_bytes"] for part, ref in pending if part.modality in {"image", "pdf", "office"}),
        )

    media = [part for part, _ in pending]
    for images, group in groupby(pending, key=lambda pair: pair[0].modality == "image"):
        for batch in batched(group, 8 if images else 1):
            await asyncio.to_thread(_materialize_media, batch, image_encodings or {})
    if image_encodings is not None:
        # Retain only the last candidate, keyed by source MIME (normalization may change it).
        image_encodings.clear()
        image_encodings.update({
            (ref["sha256"], ref["mime_type"]): (part.mime_type, part.data_url)
            for part, ref in pending if part.modality == "image" and part.data_url and ref.get("sha256")
        })
    for part, attachment in pending:
        if part.status == "ready" and part.modality in {"pdf", "office"} and document_tokens is not None:
            document_tokens[attachment["id"]] = document_input_tokens(
                attachment.get("page_count", 1) if part.modality == "pdf" else 0,
                attachment.get("text_characters", 0), characters_per_token,
            )
    unavailable_count = sum(item.status != "ready" for item in media)
    if unavailable_count:
        logger.warning(
            "%s attachment file(s) could not be sent to the provider", unavailable_count
        )
    media.extend(direct_media)
    return projected_messages, media


def _direct_provider_media(
    inputs: list[ProviderMediaInput],
    *,
    message_count: int,
    visual_bytes: int,
) -> list[ProviderMedia]:
    media: list[ProviderMedia] = []
    for item in inputs:
        if (type(item.message_index) is not int or not 0 <= item.message_index < message_count
                or not isinstance(item.data, bytes) or not item.data or not isinstance(item.mime_type, str)):
            raise ProviderError("Invalid direct media input", code="provider.configurationInvalid")
        if item.modality != "image":
            if item.modality == "audio" and item.mime_type in _AUDIO_FORMATS:
                limit = MAX_PROVIDER_AUDIO_BYTES
            elif item.modality == "video" and item.mime_type in PROVIDER_VIDEO_MIMES:
                limit = MAX_PROVIDER_VIDEO_BYTES
            else:
                raise ProviderError("Unsupported direct media input", code="provider.configurationInvalid")
            if len(item.data) > limit:
                raise ProviderError("Direct media input is too large", code="provider.responseTooLarge")
        part = ProviderMedia(item.message_index, item.mime_type, modality=item.modality)
        try:
            size = _encode_media(part, item.data)
        except AttachmentError as exc:
            raise ProviderError("Invalid direct media input", code="provider.invalidResponse") from exc
        if item.modality == "image":
            visual_bytes += size
            if visual_bytes > MAX_PROVIDER_IMAGE_BYTES:
                raise ProviderError("Combined visual inputs are too large", code="provider.responseTooLarge")
        media.append(part)
    return media


def _codex_http_error_code(exc: httpx.RequestError) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "provider.timeout"
    if isinstance(exc, (httpx.NetworkError, httpx.RemoteProtocolError)):
        return "provider.connectionInterrupted"
    return "provider.invalidResponse"


async def _with_retries(
    operation: Callable[[], Awaitable[ProviderResult]],
    can_retry: Callable[[], bool] | None = None,
    on_retry: Callable[[int, int, int | None, str, float], Awaitable[None]] | None = None,
    *, codex_turn: bool = False,
    used_responses_websocket: Callable[[], bool] | None = None,
    on_decision: Callable[[str, str], None] | None = None,
    can_retry_unclassified_socket: Callable[[], bool] | None = None,
) -> ProviderResult:
    extended_delays = (*_RETRY_DELAYS, 10.0) if _RETRY_DELAYS else _RETRY_DELAYS
    delays = extended_delays if codex_turn else _RETRY_DELAYS

    def retry_blocked(attempt: int) -> str | None:
        if attempt == len(delays):
            return "retryBudgetExhausted"
        if can_retry and not can_retry():
            return "responseAlreadyStarted"
        return None

    for attempt in range(len(extended_delays) + 1):
        fallback = False
        retry_reason = "transientError"
        try:
            return await operation()
        except ProviderError as exc:
            socket_attempt = used_responses_websocket is not None and used_responses_websocket()
            if socket_attempt:
                # HTTP fallback consumes the same attempt budget as the socket.
                delays = extended_delays
            status_code = exc.status_code
            error_code = exc.public_code
            fallback = isinstance(exc, RetryOverHttp)
            transient = fallback or exc.status_code == 429 or (
                exc.status_code is not None and exc.status_code >= 500
            ) or ((socket_attempt or codex_turn) and error_code in {"provider.connectionInterrupted", "provider.timeout"})
            blocked = (
                "nonRetryableError" if not transient or error_code in {"agent.contextWindowExceeded", "provider.invalidResponse"}
                else retry_blocked(attempt)
            )
            if (isinstance(exc, RetrySocketOnce) and socket_attempt
                    and can_retry_unclassified_socket and can_retry_unclassified_socket()):
                blocked = retry_blocked(attempt)
                retry_reason = "unclassifiedSocketError"
            if blocked:
                if on_decision:
                    on_decision("abort", blocked)
                raise
            delay = (
                exc.retry_after
                if exc.retry_after is not None
                else 0.0 if fallback and not (socket_attempt or codex_turn) else delays[attempt]
            )
        except httpx.RequestError as exc:
            status_code = None
            error_code = "provider.unavailable"
            if codex_turn:
                error_code = _codex_http_error_code(exc)
                if error_code == "provider.invalidResponse":
                    if on_decision:
                        on_decision("abort", "nonRetryableError")
                    raise ProviderError("Invalid provider transport data", code="provider.invalidResponse") from exc
            if blocked := retry_blocked(attempt):
                if on_decision:
                    on_decision("abort", blocked)
                raise ProviderError(
                    "Provider network request failed", code=error_code
                ) from exc
            delay = delays[attempt]
        next_attempt = attempt + 2
        total_attempts = len(delays) + 1
        delay = min(delay, 30.0)
        if on_decision:
            if fallback:
                on_decision("fallback", "transportFallback")
            else:
                on_decision("retry", retry_reason)
        logger.info(
            "Retrying transient provider request (attempt %s/%s in %.1f seconds)",
            next_attempt,
            total_attempts,
            delay,
        )
        if on_retry:
            await on_retry(next_attempt, total_attempts, status_code, error_code, delay)
        await asyncio.sleep(delay)
    raise ProviderError("Provider request failed", code="provider.requestFailed")


def _same_json_order(left: Any, right: Any) -> bool:
    """Check ordering and scalar types that Python equality ignores on otherwise equal inputs."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return tuple(left) == tuple(right) and all(_same_json_order(left[k], right[k]) for k in left)
    if isinstance(left, (list, tuple)):
        return all(_same_json_order(a, b) for a, b in zip(left, right, strict=True))
    return not isinstance(left, float) or repr(left) == repr(right)


@dataclass(frozen=True, slots=True, repr=False)
class _RequestInputs:
    provider: LlmProviderConfig
    model: ModelConfig
    messages: list[dict]
    tools: list[dict]
    tool_choice: str
    timeout: float
    trust: TrustLevel | None
    protected: bool | None
    protection_key: bytes | None
    media: list[ProviderMediaInput] | None
    cache_key: str | None
    effort: ReasoningEffort | str | None
    selected: list[ProviderMediaSelection] | None
    binding: dict | None
    chat: bool
    run_id: UUID | None
    live_refs: frozenset[str]

    def snapshot(self, schemas: _PreparedTools | None) -> _RequestInputs:
        # Keep each row private but copy only nested state, not scalar fields or
        # the already detached schema tree. Most attachment lists are empty and
        # computer bindings contain only strings.
        memo = {id(schemas.source): schemas.source} if schemas else {}
        for source in self.messages:
            if id(source) in memo:
                continue
            row = memo[id(source)] = dict(source)
            for key, value in source.items():
                if value is None or type(value) in (str, bool, int, float):
                    continue
                if type(value) is list and not value:
                    row[key] = memo.setdefault(id(value), [])
                elif type(value) is dict and all(v is None or type(v) is str for v in value.values()):
                    row[key] = memo.setdefault(id(value), value.copy())
                else:
                    row[key] = deepcopy(value, memo)
        return deepcopy(self, memo)

    def matches(self, other: _RequestInputs) -> bool:
        return (
            self == other
            and _same_json_order(self.tools, other.tools)
            and _same_json_order(self.messages, other.messages)
            and _same_json_order(self.binding, other.binding)
            and _same_json_order(self.provider.config, other.provider.config)
            and _same_json_order(self.model.config, other.model.config)
            and _same_json_order(self.model.discovery_metadata, other.model.discovery_metadata)
        )


@dataclass(repr=False, frozen=True)
class PreparedRequest:
    _request: ProviderRequest
    adapter: ProviderAdapter
    api_type: ApiType
    pseudonymizer: RequestPseudonymizer | None
    estimated_input_tokens: int
    replay_binding: dict[str, Any]
    _inputs: _RequestInputs
    document_tokens: dict[str, int]
    configuration_changed: bool = False
    counted_tokens: int | None = None
    count_source: str = "estimate"
    measured_tokens: int = 0
    evicted: frozenset[str] = frozenset()
    _media_sources: tuple[tuple, ...] = field(default=(), repr=False)
    _projected: ProviderRequest | None = field(default=None, repr=False)
    _reference_rows: dict[int, tuple[dict, dict[int | None, str], set[str]]] = field(default_factory=dict, repr=False)
    reused_refs: frozenset[str] = field(default_factory=frozenset, repr=False)
    _reference_offset: int = 0

    def _reference_fields(self, owner: UUID, session: UUID, index: int):
        # A receipt is not a credential. It expires on restart and cannot cross a fork or route.
        row = self._request.messages[index + self._reference_offset]
        for field_id, original in self._reference_rows[index][1].items():
            if field_id is None:
                wire = row.get("content")
            else:
                calls = row.get("tool_calls") or ()
                wire = tool_arguments_json(calls[field_id]) if field_id < len(calls) else None
            binding = (str(owner), str(session), self._request.continuation_scope, self._inputs.binding,
                       str(self._inputs.run_id) if "run-secret:" in original else None,
                       row["role"], field_id, original, wire)
            tag = hashlib.blake2b(json.dumps(binding, sort_keys=True).encode(), key=_REFERENCE_KEY, digest_size=16)
            yield wire, tag.hexdigest()

    def delivered_references(self, body, owner: UUID, session: UUID) -> tuple[str, ...]:
        """Only exact fields present after serialization and privacy processing count."""
        pending = {}
        for index, (_, fields, _) in self._reference_rows.items():
            if not self._inputs.run_id and any("run-secret:" in text for text in fields.values()):
                continue
            for wire, tag in self._reference_fields(owner, session, index):
                if wire:
                    pending.setdefault(wire, set()).add(tag)
        sent = set()

        def visit(item):
            if isinstance(item, str):
                if item in pending:
                    sent.update(pending[item])
            elif isinstance(item, list):
                for part in item:
                    visit(part)
            elif isinstance(item, dict):
                for key in ("content", "text", "output", "arguments", "tool_calls", "function"):
                    if key in item:
                        visit(item[key])
                if item.get("type") == "tool_use":
                    visit(json.dumps(item.get("input"), sort_keys=True))

        visit(body.get("input", body.get("messages", [])))
        return tuple(sorted(sent))

    def _finish(self, lengths: InputLengths | None = None) -> PreparedRequest:
        request = self._request
        if self.pseudonymizer is not None:
            scope = request.continuation_scope
            try:
                request = replace(request, messages=self.pseudonymizer.protect_messages(
                    request.messages, replay_scope=scope if "pseudonymizationKey" in scope else None,
                    replay_fields=_REPLAY_FIELDS[self.api_type],
                ))
            except PseudonymizationError as exc:
                raise _pseudonymization_provider_error(exc) from exc
            if len(request.messages) > len(self._request.messages):
                request.configuration_updates = {i + 1: v for i, v in request.configuration_updates.items()}
                request.media = [replace(p, message_index=p.message_index + 1) for p in request.media]
        reasoning = {}
        if self.api_type == "responses":
            body = _responses_body(request, reasoning_token_estimates=reasoning)
        elif self.api_type == "messages":
            body = anthropic.messages_body(request)
        else:
            body = _chat_body(request)
        if self.pseudonymizer is not None:
            self.pseudonymizer.retain_transmitted(body)
        estimate = estimate_request_input_tokens(
            body, self._inputs.model.characters_per_token, reasoning_token_estimates=reasoning,
            document_tokens=tuple(self.document_tokens.values()), lengths=lengths,
        )
        return replace(self, _request=request, estimated_input_tokens=estimate,
                       _reference_offset=len(request.messages) - len(self._request.messages))

    def projected_content(self, index: int) -> str:
        return self._projected.messages[index].get("content") or ""

    def for_compaction(self, cut: int, omitted: set[int], reminder: str | None = None, *,
                       sample: ChatUsageSample | None = None, owner: UUID | None = None, session: UUID | None = None,
                       receipts: tuple[str, ...] = (), reusable: frozenset[int] = frozenset()) -> PreparedRequest:
        from mato_loop_backend.agent.context import ContextManager

        chat = self._projected
        if chat is None or not 0 < cut <= len(chat.messages):
            raise RuntimeError("Invalid chat prefix")
        messages = ContextManager.summary_messages("", prefix=chat.messages[:cut], reminder=reminder)
        reused = set()
        if receipts and owner and session and self._reference_rows:
            confirmed = set(receipts)
            omitted = set(omitted)
            for i, (row, _, refs) in self._reference_rows.items():
                if i >= cut or (i in omitted and i not in reusable):
                    continue
                if all(wire and tag in confirmed for wire, tag in self._reference_fields(owner, session, i)):
                    messages[i] = row
                    reused.update(refs)
                    omitted.discard(i)
        for i in omitted:
            messages[i] = {k: messages[i][k] for k in ("role", "tool_call_id") if k in messages[i]} | {"content": ""}
        request = replace(chat, messages=messages, user_initiated=True,
                          media=[p for p in chat.media if p.message_index < cut and p.message_index not in omitted],
                          configuration_updates={i: v for i, v in chat.configuration_updates.items() if i <= cut})
        documents = {key: self.document_tokens[key] for i, _, _, key, *_ in self._media_sources
                     if i < cut and i not in omitted and key in self.document_tokens}
        inputs = replace(self._inputs, messages=messages, chat=False, selected=None, media=None, live_refs=frozenset())
        privacy = self.pseudonymizer.new_request() if self.pseudonymizer else None
        summary = PreparedRequest(request, self.adapter, self.api_type, privacy, 0, self.replay_binding, inputs, documents,
                                  reused_refs=frozenset(reused))._finish()
        # Match the chat's source IDs before projection strips them. Never copy them or its
        # restoration state into the handoff. A different media selection invalidates the count.
        if sample and not omitted and len(request.media) == len(chat.media) and (history := self._usage_history(cut)):
            total = sample.calibrated_tokens(history, summary.estimated_input_tokens)
            if total is not None:
                return summary.priced(total, "usage-calibrated", measured=sample.actual)
        return summary

    @property
    def input_tokens(self) -> int:
        return self.estimated_input_tokens if self.counted_tokens is None else self.counted_tokens

    @property
    def reserved_output_tokens(self) -> int:
        return generation_reserve(self._inputs.model)

    def priced(self, tokens: int, source: str, *, measured: int = 0) -> PreparedRequest:
        guarded_input_tokens(tokens, measured)
        return replace(self, counted_tokens=tokens, count_source=source, measured_tokens=measured)

    def replay_sources(self, *markers: str) -> list[dict]:
        return [{key: deepcopy(value) for key, value in message.items() if key == "source_message_id" or key in markers}
                for message in self._inputs.messages if "source_message_id" in message or any(k in message for k in markers)]

    def detached(self, messages: list[dict], run_id: UUID | None) -> PreparedRequest:
        if not self._inputs.chat or self._inputs.run_id != run_id or self._inputs.messages != messages:
            raise RuntimeError("Chat request inputs changed after context preparation")
        # Detach the selected candidate, not the shared text cache or the adapter.
        # The request-local restorer needs only its retained reverse mapping.
        memo = {id(self.adapter): self.adapter}
        if self.pseudonymizer is not None:
            memo[id(self.pseudonymizer)] = self.pseudonymizer.for_restoration()
        return deepcopy(replace(self, _projected=None), memo)

    @property
    def request(self) -> ProviderRequest:
        return deepcopy(self._request)

    @property
    def reasoning_configuration(self) -> dict[str, Any] | None:
        return deepcopy(self._request.reasoning_configuration)

    def marked_messages(self, *markers: str) -> list[dict[str, Any]]:
        """Copy only the messages needed for recording context updates, in wire order."""
        return deepcopy([message for message in self._request.messages if any(key in message for key in markers)])

    def request_for_transport(self) -> ProviderRequest:
        if any((saved := message.get("_host_context_destination")) and saved != self.replay_binding
               for message in self._request.messages):
            raise ProviderError("Context replay scope does not match the request", code="provider.configurationInvalid")
        return self.request

    @property
    def source_messages(self) -> list[dict[str, Any]]:
        return deepcopy(self._inputs.messages)

    @property
    def image_count(self) -> int:
        return sum(item.status == "ready" and item.mime_type.startswith("image/") for item in self._request.media)

    @property
    def has_media(self) -> bool:
        return bool(self._request.media)

    @property
    def usage_history(self) -> UsageHistory | None:
        return self._usage_history(None)

    def _usage_history(self, cut: int | None) -> UsageHistory | None:
        if self.api_type not in {"responses", "chat_completions"}:
            return None
        if len(self._media_sources) != len(self._request.media):
            # Missing files and transient helper inputs have no verified measurement binding.
            return None
        messages: Iterable[dict] = self._inputs.messages
        if cut is not None:
            messages = islice((row for row in self._inputs.messages if not row.get(CONFIGURATION_MARKER)), cut)
        sources = []
        for item in messages:
            if boundary := item.get("_host_checkpoint"):
                sources.append((f"checkpoint:{boundary}", hashlib.sha256(item["content"].encode()).hexdigest()))
            elif source := item.get("source_message_id"):
                sources.append((item["role"], source))
        # Bind the entire ordered selection, not just media in the old prefix:
        # appending one image must invalidate the sample too. Only text can cross models.
        scope = self._request.continuation_scope
        if self.has_media:
            route = (scope, self._media_sources)
        else:
            excluded = {"modelConfigId", "apiModelId", "serviceTier"}
            route = {key: value for key, value in scope.items() if key not in excluded}
        return (self.api_type, self._inputs.model.characters_per_token, route,
                self._inputs.binding or self.replay_binding), sources

    async def token_fingerprint(self) -> str | None:
        # Only the first lookup serializes the private snapshot.
        if "input_token_fingerprint" in vars(self):
            return self.input_token_fingerprint
        return await asyncio.to_thread(lambda: self.input_token_fingerprint)

    @cached_property
    def input_token_fingerprint(self) -> str | None:
        if self.has_media or self.api_type not in {"responses", "chat_completions"}:
            return None
        body = (_responses_body(self._request) if self.api_type == "responses"
                else chat_token_count_payload(self._request))
        payload = [self.api_type, self._request.continuation_scope, body]
        return hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _SealedChat:
    """One context-owned dispatch. Public reads never expose mutable provider state."""

    __candidate: PreparedRequest
    usage: UsageContext
    __commit: Callable[[], Awaitable[None]]
    checkpoint_id: UUID | None
    safety_reserve_tokens: int
    max_output_tokens: int | None
    checkpoint_reason: str | None
    _claimed: bool = field(default=False, init=False)
    committed: bool = field(default=False, init=False)

    @property
    def request(self):
        return self.__candidate.request

    def diagnostics(self):
        inputs = self.__candidate._inputs
        return {
            "providerId": str(inputs.provider.id), "providerName": inputs.provider.name,
            "adapterType": inputs.provider.adapter_type,
            "modelConfigId": str(inputs.model.id), "modelId": inputs.model.model_id,
            "trustLevel": self.__candidate.replay_binding["trust"],
            "reasoningEffort": inputs.effort, "toolChoice": inputs.tool_choice, "timeoutSeconds": inputs.timeout,
            "estimatedInputTokens": self.input_tokens, "reservedOutputTokens": self.reserved_output_tokens,
            "imageCount": self.__candidate.image_count, "messageCount": len(inputs.messages), "toolCount": len(inputs.tools),
        }

    @property
    def reasoning_configuration(self):
        return self.__candidate.reasoning_configuration

    @property
    def input_tokens(self):
        return self.__candidate.input_tokens

    @property
    def reserved_output_tokens(self):
        reserve = self.__candidate.reserved_output_tokens
        return min(reserve, self.max_output_tokens) if self.max_output_tokens is not None else reserve

    def request_for_transport(self):
        return self.__candidate.request_for_transport()

    def _claim(self, usage, callback):
        if self._claimed or self.committed or self.usage != usage or not callable(callback):
            raise RuntimeError("Invalid chat dispatch or missing context commit")
        object.__setattr__(self, "_claimed", True)
        return self.__candidate

    async def commit_context(self):
        if self.committed:
            raise RuntimeError("Chat context already committed")
        await self.__commit()
        object.__setattr__(self, "committed", True)


_REPLAY_FIELDS = {
    # Responses serialization consumes usage only for its local token estimate.
    "responses": ("responses_output_items", "responses_phase", "usage"),
    "chat_completions": ("chat_reasoning_details", "chat_reasoning_content"),
    "messages": (anthropic.REPLAY_KEY,),
}


async def _start_usage(context: UsageContext | None, provider: LlmProviderConfig, model: ModelConfig) -> UUID | None:
    if context is not None:
        try:
            return await start_attempt(context, provider, model)
        except Exception as exc:
            logger.warning("Could not start token usage attempt: %s", type(exc).__name__)
    return None


async def _record_attempt(
    attempt_id: UUID, usage: dict[str, int], *, status: str, reported_usage: ReportedUsage | None = None,
) -> None:
    try:
        await finish_attempt(attempt_id, usage, status=status, reported_usage=reported_usage)
    except Exception as exc:
        logger.warning("Could not finish token usage attempt: %s", type(exc).__name__)


def parse_classifier_response(content: str | bytes) -> dict[str, Any]:
    payload = json.loads(content, object_pairs_hook=unique_fields)
    if not isinstance(payload, dict):
        raise ValueError("Invalid classifier response")
    return payload


class DecisionChoice(BaseModel):
    type: Literal["choice"] = "choice"
    choice: str
    probabilities: dict[str, Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]]
    truncated: StrictBool = False


class ProviderService:
    @staticmethod
    async def decide(
        db: AsyncSession, *, provider: LlmProviderConfig, model: ModelConfig,
        state: dict[str, Any], questions: dict[str, dict[str, Any]], usage_context: UsageContext, timeout: float,
    ) -> dict[str, DecisionChoice]:
        """Score host-defined options without text generation, replay state or tools."""
        if (provider.adapter_type not in {"lemonade", "openai-compatible"} or model.provider_id != provider.id
                or provider.config.get("api_type") == "messages"
                or not provider.enabled or not model.enabled or model.capabilities != {ModelCapability.DECISION}
                or provider.owner_id not in (None, usage_context.user_id)):
            raise ProviderError("Unsupported decision target", code="provider.modelCapabilityUnavailable")
        endpoint = PROVIDER_ADAPTERS[provider.adapter_type].endpoint(provider)
        if not endpoint:
            raise ProviderError("Missing decision endpoint", code="provider.configurationInvalid")
        auth = _api_key_payload(await _provider_credential(db, provider))
        if effective_model_pseudonymization(provider, model):
            state = await asyncio.to_thread(RequestPseudonymizer().protect_value, state)
        attempt = await _start_usage(usage_context, provider, model)
        usage = {}
        status = "failed"
        try:
            response = await lemonade.post_json(
                url=f"{endpoint}/systemone", api_key=auth.get("api_key"),
                payload={"model": model.model_id, "state": state, "questions": questions},
                timeout=timeout, max_bytes=64 * 1024, operation="systemone",
            )
            payload = parse_classifier_response(response.content)
            usage = openai_compatible._normalize_usage(payload.get("usage"))
            raw = payload.get("answers")
            if not isinstance(raw, dict) or raw.keys() != questions.keys():
                raise ValueError("Missing or unexpected decision answers")
            answers = {key: DecisionChoice.model_validate(value) for key, value in raw.items()}
            for key, answer in answers.items():
                scores = answer.probabilities
                if (answer.truncated or scores.keys() != questions[key]["criteria"].keys()
                        or not math.isclose(sum(scores.values()), 1, abs_tol=0.001)
                        or scores.get(answer.choice) != max(scores.values())):
                    raise ValueError("Invalid decision scores")
            status = "completed"
            return answers
        finally:
            if attempt is not None:
                await _record_attempt(attempt, usage, status=status)

    @staticmethod
    def context_destination(provider: LlmProviderConfig, trust: TrustLevel, protected: bool) -> dict:
        return {"provider": str(provider.id), "trust": trust.value, "protected": protected}

    @staticmethod
    async def count_input_tokens(
        db: AsyncSession, *, provider: LlmProviderConfig, prepared: PreparedRequest,
    ) -> int | None:
        if (
            provider.adapter_type != "openai-compatible"
            or prepared._inputs.provider != provider
            or prepared.api_type != "chat_completions"
            or not provider.config.get("base_url")
            or prepared._request.media
        ):
            return None
        payload = _api_key_payload(await _provider_credential(db, provider))
        request = await asyncio.to_thread(prepared.request_for_transport)
        return await count_chat_tokens(provider, request, api_key=payload.get("api_key"))

    @staticmethod
    async def discover_models(
        db: AsyncSession,
        *,
        provider: LlmProviderConfig,
        timeout: float = 30,
    ) -> list[DiscoveredModel]:
        credential = await _provider_credential(db, provider)
        adapter = PROVIDER_ADAPTERS.get(provider.adapter_type)
        if adapter is None:
            raise ProviderError(
                "Provider does not support model discovery",
                code="provider.discoveryUnsupported",
            )
        return await adapter.discover(
            _adapter_runtime(), db, provider, credential, timeout
        )

    @staticmethod
    async def prepare_request(
        *,
        provider: LlmProviderConfig,
        model: ModelConfig,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: Literal["auto", "required", "none"] = "auto",
        timeout: float = 300,
        target_trust_level: TrustLevel | None = None,
        pseudonymization_enabled: bool | None = None,
        pseudonymization_key: bytes | None = None,
        pseudonymization_cache: ProtectionCache | None = None,
        replay_binding: dict[str, Any] | None = None,
        media_inputs: list[ProviderMediaInput] | None = None,
        prompt_cache_key: str | None = None,
        reasoning_effort: ReasoningEffort | str | None = None,
        prepared_request: PreparedRequest | None = None,
        preparation_cache: PreparationCache | None = None,
        image_encodings: ImageEncodings | None = None,
        selected_media: list[ProviderMediaSelection] | None = None,
        chat: bool = False,
        run_id: UUID | None = None,
        cpu_owner: UUID | None = None,
        live_refs: set[str] | None = None,
    ) -> PreparedRequest:
        """Prepare original candidate messages locally, without settings, auth, or transport."""
        if model.provider_id != provider.id:
            raise ProviderError(
                "Model and provider do not belong together",
                code="provider.configurationInvalid",
            )
        if ModelCapability.CHAT not in model.capabilities:
            raise ProviderError(
                "Model does not support chat",
                code="provider.modelCapabilityUnavailable",
            )
        adapter = PROVIDER_ADAPTERS.get(provider.adapter_type)
        if adapter is None:
            raise ProviderError(
                "Unsupported provider adapter", code="provider.configurationInvalid"
            )
        api_type = adapter.api_type(provider, model)
        if api_type == "messages" and provider.adapter_type == "openai-compatible" and tools and not model.supports_tools:
            raise ProviderError("Model does not support tools", code="provider.modelCapabilityUnavailable")
        schemas = preparation_cache._project(provider, model, tools, api_type) if preparation_cache else None
        inputs = _RequestInputs(
            provider, model, messages, schemas.source if schemas else tools, tool_choice, timeout, target_trust_level,
            pseudonymization_enabled, pseudonymization_key, media_inputs,
            prompt_cache_key, reasoning_effort, selected_media, replay_binding, chat, run_id,
            frozenset(live_refs or ()),
        )
        if prepared_request is not None and prepared_request._inputs.matches(inputs):
            return prepared_request
        # Snapshot before yielding. Render and protect from this private source instead
        # of deep-copying both the source and the finished provider request afterwards.
        inputs = inputs.snapshot(schemas)
        provider, model, messages = inputs.provider, inputs.model, inputs.messages
        replay_binding, media_inputs, selected_media = inputs.binding, inputs.media, inputs.selected
        model_trust_level = target_trust_level or effective_model_trust(provider, model)
        use_pseudonymization = (
            pseudonymization_enabled
            if pseudonymization_enabled is not None
            else effective_model_pseudonymization(provider, model)
        )
        binding = ProviderService.context_destination(provider, model_trust_level, use_pseudonymization)
        profile = configured_reasoning_profile(model)
        if api_type == "responses" and not (
            adapter.reasoning_profile_for_responses or profile and profile.supports_responses
        ):
            profile = None
        effective_reasoning_effort = (
            ReasoningEffort(reasoning_effort)
            if reasoning_effort is not None
            else profile.default_effort if profile else model.reasoning_effort
        )
        if profile and effective_reasoning_effort is not None and effective_reasoning_effort not in profile.options:
            raise ProviderError(
                "Model does not support the selected reasoning effort",
                code="provider.modelCapabilityUnavailable",
            )
        wire_model = model.model_id
        if adapter.model_prefix:
            wire_model = model.discovery_metadata.get("api_model_id") or wire_model.removeprefix(adapter.model_prefix)
        endpoint = adapter.endpoint(provider)
        service_tier = model.discovery_metadata.get("service_tier") if adapter.codex_auth else None
        continuation_scope = {
            "adapterType": provider.adapter_type,
            "providerId": str(provider.id),
            "modelConfigId": str(model.id),
            "apiType": api_type,
            "apiModelId": wire_model,
            "serviceTier": service_tier,
            "credentialId": str(provider.credential_id) if provider.credential_id else None,
            "endpoint": endpoint,
            "trustLevel": model_trust_level.value,
            "pseudonymization": "enabled" if use_pseudonymization else "disabled",
        }
        document_tokens: dict[str, int] = {}
        modalities = native_modalities(provider, model)
        evicted = set()
        max_items = chat_media_limit(model) if chat else MAX_PROVIDER_IMAGES
        if chat:
            from mato_loop_backend.agent.context import ContextManager

            if selected_media is not None or media_inputs is not None:
                raise RuntimeError("Chat media must come from the projected messages")
            messages, selected_media = await ContextManager.prepare_provider_inputs(
                messages, modalities=modalities, evicted=evicted, active_run_id=str(run_id) if run_id else None,
                max_items=max_items, cpu_owner=cpu_owner,
            )
            # A live microphone segment is part of the sealed turn, never a stored attachment.
            if len(messages) > 1 and isinstance(audio := messages[1].get('_voice_audio'), ProviderMediaInput):
                if selected_media or messages[1]['role'] != 'user' or audio.modality != 'audio' or audio.message_index != 1:
                    raise RuntimeError('Invalid voice projection')
                messages = [messages[0], {k: v for k, v in messages[1].items() if k != '_voice_audio'}, *messages[2:]]
                media_inputs = [audio]
        retained = [] if chat else None
        reference_rows = {}
        provider_messages, media = await _provider_projection(
            messages,
            modalities=modalities,
            max_items=max_items,
            media_inputs=media_inputs,
            selected_media=selected_media,
            document_tokens=document_tokens, characters_per_token=model.characters_per_token,
            image_encodings=image_encodings if chat else None,
            preparation_cache=preparation_cache if chat else None, protected=use_pseudonymization,
            retained=retained, live_refs=inputs.live_refs, reference_rows=reference_rows,
        )
        pseudonymizer = (
            RequestPseudonymizer(
                key=pseudonymization_key, protection_cache=pseudonymization_cache
            ) if use_pseudonymization else None
        )
        if pseudonymizer is not None and pseudonymization_key is not None and replay_binding:
            continuation_scope.update(
                pseudonymizationKey=pseudonymizer.replay_scope_id(),
                replayDestination=replay_binding,
            )
        responses_reasoning_rejected = api_type == "responses" and (
            (json.dumps(continuation_scope, sort_keys=True), wire_model, prompt_cache_key)
            in _rejected_responses_reasoning
            or any(
                replay_data(message, continuation_scope).get("responses_reasoning_rejected_for") == wire_model
                for message in provider_messages
            )
        )
        request = ProviderRequest(
            model=wire_model,
            messages=provider_messages,
            tools=schemas.projected if schemas else _project_provider_tools(provider, model, inputs.tools),
            tool_choice=tool_choice,
            stream=model.supports_streaming,
            include_usage=model.supports_streaming and adapter.include_stream_usage and api_type != "messages",
            supports_parallel_tool_calls=(
                model.supports_tools and model.supports_parallel_tool_calls
            ),
            temperature=(
                None
                if adapter.omit_generation_options
                else _temperature_option(model.config)
            ),
            timeout=timeout,
            reasoning_summary=adapter.force_reasoning_summary or model.reasoning_summary,
            reasoning_effort=(
                None
                if profile
                and profile.supports_disable
                and effective_reasoning_effort == ReasoningEffort.NONE
                else effective_reasoning_effort
            ),
            enable_thinking=(
                effective_reasoning_effort != ReasoningEffort.NONE
                if effective_reasoning_effort is not None
                and (
                    profile is not None
                    and profile.supports_disable
                    or adapter.controls_thinking_without_profile
                )
                else None
            ),
            prompt_cache_key=prompt_cache_key if adapter.supports_prompt_cache else None,
            user_initiated=ends_with_user_turn(messages),
            copilot_websocket=(adapter.adapter_type == "github-copilot"
                              and model.discovery_metadata.get("copilot_websocket") is True),
            service_tier=service_tier,
            continuation_scope=continuation_scope,
            responses_reasoning_rejected=responses_reasoning_rejected,
            media=media,
        )
        if adapter.adapter_type == "anthropic":
            request.anthropic_system_updates = model.config.get("anthropic_system_updates", anthropic.supports_system_updates(request.model)) is True
            if model.discovery_metadata.get("anthropic_adaptive_thinking") is True:
                request.enable_thinking = effective_reasoning_effort != ReasoningEffort.NONE
            else:
                request.reasoning_effort = None
        elif api_type == "messages":
            if (model.discovery_metadata.get("anthropic_adaptive_thinking") is True
                    or (is_minimax(provider) and profile) or model.reasoning_fallback):
                request.enable_thinking = effective_reasoning_effort != ReasoningEffort.NONE
            else:
                request.enable_thinking = None
                request.reasoning_effort = None
        updates: dict[int, str] = {}
        if (adapter.codex_auth and model.discovery_metadata.get("supports_reasoning_effort_updates") is True
                and request.reasoning_effort is not None):
            from mato_loop_backend.providers.codex.configuration import reasoning_configuration

            request.reasoning_effort, updates, request.reasoning_configuration = reasoning_configuration(
                messages, continuation_scope, request.reasoning_effort,
            )
        if updates or any(message.get(CONFIGURATION_MARKER) for message in request.messages):
            # Keep source, wire and media indices aligned. Two changes can be adjacent.
            visible = []
            positions = []
            for message in request.messages:
                positions.append(len(visible))
                if not message.get(CONFIGURATION_MARKER):
                    visible.append(message)
            positions.append(len(visible))
            request.messages = visible
            for part in request.media:
                part.message_index = positions[part.message_index]
            changes = {}
            for index, value in updates.items():
                changes.setdefault(positions[index], []).append(value)
            request.configuration_updates = {key: tuple(values) for key, values in changes.items()}

        media_sources = tuple(
            (part.message_index, part.modality, part.mime_type, ref.attachment["id"],
             ref.attachment.get("file_id"), ref.attachment.get("file_revision"), ref.attachment.get("sha256"))
            for ref, part in zip(selected_media, request.media, strict=True) if part.status == "ready"
        ) if chat and selected_media else ()
        prepared = PreparedRequest(
            request, adapter, api_type, pseudonymizer, 0,
            binding, inputs, document_tokens, len(inputs.messages) in updates, evicted=frozenset(evicted),
            _media_sources=media_sources, _projected=replace(request, messages=retained) if chat else None,
            _reference_rows=reference_rows,
        )
        return await asyncio.to_thread(prepared._finish, schemas.lengths if schemas else None)

    @staticmethod
    async def complete_chat(
        db: AsyncSession | None, *, prepared_request: _SealedChat, usage_context: UsageContext | None,
        before_transport: Callable[[], Awaitable[None]], on_delta=None, on_reasoning=None, on_warning=None,
        on_retry=None, can_retry_stream=None, on_transport_event=None, on_tool_signal=None, turn_state=None,
        cache_model_request=None, eval_api_key: str | None = None,
    ) -> ProviderResult:
        """Only a sealed chat can enter this path. All input and budget decisions are final."""
        if not isinstance(prepared_request, _SealedChat):
            raise RuntimeError("Chat requests must be sealed by ContextManager before dispatch")
        candidate = prepared_request._claim(usage_context, before_transport)
        return await ProviderService._dispatch(
            db, prepared_request=candidate, chat=prepared_request, usage_context=usage_context,
            eval_api_key=eval_api_key,
            before_transport=before_transport, on_delta=on_delta, on_reasoning=on_reasoning, on_warning=on_warning,
            on_retry=on_retry, can_retry_stream=can_retry_stream, on_transport_event=on_transport_event,
            on_tool_signal=on_tool_signal, turn_state=turn_state, cache_model_request=cache_model_request,
            reserved_output_tokens=prepared_request.reserved_output_tokens,
            safety_reserve_tokens=prepared_request.safety_reserve_tokens, max_output_tokens=prepared_request.max_output_tokens,
        )

    @staticmethod
    async def complete(db: AsyncSession, *, usage_context: UsageContext | None = None,
                       prepared_request: PreparedRequest | None = None, **options) -> ProviderResult:
        """Helpers and isolated evaluations have no chat replay or commit authority."""
        if isinstance(prepared_request, _SealedChat) or (usage_context and usage_context.purpose == "chat"):
            raise RuntimeError("Chat requests must be sealed by ContextManager before dispatch")
        return await ProviderService._dispatch(db, prepared_request=prepared_request, usage_context=usage_context,
                                               chat=None, **options)

    @staticmethod
    async def _dispatch(
        db: AsyncSession,
        *,
        chat: _SealedChat | None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
        on_reasoning: ReasoningDeltaCallback | None = None,
        on_warning: Callable[[str], Awaitable[None]] | None = None,
        on_retry: Callable[[int, int, int | None, str, float], Awaitable[None]] | None = None,
        can_retry_stream: Callable[[], bool] | None = None,
        on_transport_event: Callable[[str, dict], None] | None = None,
        on_tool_signal: Callable[[], None] | None = None,
        max_output_tokens: int | None = None,
        estimated_input_tokens: int | None = None,
        reserved_output_tokens: int | None = None,
        safety_reserve_tokens: int | None = None,
        prepared_request: PreparedRequest | None = None,
        turn_state: ProviderTurnState | None = None,
        before_transport: Callable[[], Awaitable[None]] | None = None,
        check_references: Callable[[], Awaitable[None]] | None = None,
        usage_context: UsageContext | None = None,
        cache_model_request: int | None = None,
        eval_api_key: str | None = None,
        **inputs,
    ) -> ProviderResult:
        """Dispatch one prepared request, or prepare a helper from its inputs, never both.

        estimated_input_tokens is an optional raw projection estimate, without
        proportional slack or fixed safety. Diagnostics are returned separately
        from provider usage in provider_data["output_budget"].
        An omitted safety reserve uses the stored global runtime setting; an
        explicit value preserves the caller's snapshot without another lookup.
        before_transport runs once, after credential preparation and before any completion attempt.
        """
        if prepared_request is not None and inputs:
            raise RuntimeError("Chat request inputs changed after context preparation")
        prepared = prepared_request or await ProviderService.prepare_request(**inputs)
        if prepared._inputs.chat != (chat is not None):
            raise RuntimeError("Chat requests must be sealed by ContextManager before dispatch")
        provider, model = prepared._inputs.provider, prepared._inputs.model
        # Only the private request snapshot crosses the thread boundary, never the database session.
        request = await asyncio.to_thread(prepared.request_for_transport)
        request.turn_state = turn_state
        request.usage_context = usage_context
        snapshot = None
        receipts = ()
        completed_transport = None
        replayed_thinking_blocks = None
        details = on_transport_event is not None or (chat is not None and bool(get_runtime_config().cache_eval_ledger))
        if usage_context and usage_context.purpose == "chat" and usage_context.session_id:
            from mato_loop_backend.providers import cache_diagnostics

            sources = cache_diagnostics.tool_sources(prepared._inputs.messages) if details else None

            async def observe_body(body):
                nonlocal snapshot, replayed_thinking_blocks, receipts
                if prepared._reference_rows:
                    receipts = await asyncio.to_thread(prepared.delivered_references, body, usage_context.user_id, usage_context.session_id)
                snapshot = await asyncio.to_thread(
                    cache_diagnostics.fingerprint, body, sources, moving_tail=provider.adapter_type == "anthropic",
                    projected_messages=request.messages if details else (), details=details,
                )
                if prepared.api_type == "messages":
                    replayed_thinking_blocks = sum(
                        block["type"] in {"thinking", "redacted_thinking"}
                        for message in body["messages"] for block in message["content"]
                    )

        elif prepared.reused_refs:
            if check_references is None:
                raise RuntimeError("Compaction requires a live reference check")

            async def observe_body(_body):
                # Check the final serialized request on every send, including retries.
                await check_references()
        else:
            observe_body = None
        adapter = prepared.adapter
        api_type = prepared.api_type
        pseudonymizer = prepared.pseudonymizer
        final_input_tokens = prepared.estimated_input_tokens
        if estimated_input_tokens is not None:
            # Validate before max(), which could otherwise conceal invalid negative inputs.
            guarded_input_tokens(estimated_input_tokens)
        if chat is not None:
            input_tokens = chat.input_tokens
            if prepared.count_source == "server-calibrated":
                input_tokens = max(input_tokens, final_input_tokens)
            final_input_tokens = input_tokens
        elif prepared.measured_tokens:
            input_tokens = final_input_tokens = prepared.input_tokens
        else:
            input_tokens = max(final_input_tokens, estimated_input_tokens or 0)
        measured = prepared.measured_tokens if chat is None else 0
        unknown_media = any(item.modality != "image" and item.status == "ready" for item in request.media)
        limit = output_token_limit(model, max_output_tokens)
        reserve = (
            min(2_048, limit) if limit is not None else 2_048
        ) if reserved_output_tokens is None else reserved_output_tokens
        if safety_reserve_tokens is None:
            runtime_settings = await SettingsStore.load(db, AgentRuntimeSettings)
            safety_reserve_tokens = runtime_settings.safety_reserve_tokens
        allocated = allocate_output_tokens(
            model,
            input_tokens,
            requested=max_output_tokens,
            reserved_output_tokens=reserve,
            safety_reserve_tokens=safety_reserve_tokens,
            measured=measured,
        )
        request.max_output_tokens = (
            min(allocated, anthropic.DEFAULT_MAX_TOKENS) if provider.adapter_type == "anthropic" and limit is None
            else allocated if not adapter.omit_generation_options and (limit is not None or api_type == "messages")
            else None
        )
        if api_type == "messages" and is_minimax(provider) and model.model_id in M4_MODELS:
            request.max_output_tokens = min(allocated, M4_MAX_OUTPUT)
        output_budget = {
            "estimatedInputTokens": input_tokens,
            "finalEstimatedInputTokens": final_input_tokens,
            "guardedInputTokens": guarded_input_tokens(input_tokens, measured),
            "reservedOutputTokens": reserve,
            "allocatedOutputTokens": allocated,
            "transmittedMaxOutputTokens": request.max_output_tokens,
            "safetyReserveTokens": safety_reserve_tokens,
            "manualLimit": model.max_output_tokens,
            "providerLimit": model.discovered_max_output_tokens,
            "helperLimit": max_output_tokens,
            "mode": (
                "helper" if max_output_tokens is not None
                else "manual" if model.max_output_tokens is not None else "auto"
            ),
            "estimationPolicy": ESTIMATION_POLICY,
            "mediaInputTokensUnknown": unknown_media,
        }
        stream_started = False
        warning_pending = False
        warning_emitted = False

        def note_unknown_marker() -> None:
            nonlocal warning_pending
            warning_pending = True

        async def publish_warning() -> None:
            nonlocal warning_pending, warning_emitted
            if not warning_pending or warning_emitted:
                return
            warning_pending = False
            warning_emitted = True
            if on_warning is not None:
                await on_warning(PSEUDONYMIZATION_WARNING_CODE)

        delta_restorer = None
        reasoning_restorers: dict[str, StreamingPseudonymRestorer] = {}

        async def tracked_delta(text: str) -> None:
            nonlocal stream_started
            stream_started = True
            if on_delta:
                try:
                    restored = delta_restorer.feed(text) if delta_restorer else text
                except PseudonymizationError as exc:
                    raise _pseudonymization_provider_error(exc) from exc
                await publish_warning()
                if restored:
                    await on_delta(restored)

        async def tracked_reasoning(text: str, kind: str) -> None:
            nonlocal stream_started
            stream_started = True
            if on_reasoning:
                restorer = reasoning_restorers.get(kind)
                if pseudonymizer is not None and restorer is None:
                    restorer = StreamingPseudonymRestorer(
                        pseudonymizer,
                        unknown_marker_replacement=_UNKNOWN_MARKER_REPLACEMENT,
                        on_unknown_marker=note_unknown_marker,
                    )
                    reasoning_restorers[kind] = restorer
                try:
                    restored = restorer.feed(text) if restorer else text
                except PseudonymizationError as exc:
                    raise _pseudonymization_provider_error(exc) from exc
                await publish_warning()
                if restored:
                    await on_reasoning(restored, kind)

        delta_callback = tracked_delta if on_delta else None
        reasoning_callback = tracked_reasoning if on_reasoning else None

        async def finalize(result: ProviderResult) -> ProviderResult:
            result.reference_receipts = receipts
            if snapshot is not None:
                scope = (usage_context.user_id, usage_context.session_id)
                diagnostic = cache_diagnostics.observe(
                    scope, snapshot, result.usage,
                    checkpoint=chat.checkpoint_id if chat else None,
                    checkpoint_reason=chat.checkpoint_reason if chat else None,
                    destination=request.continuation_scope, messages=prepared._inputs.messages,
                    evicted=len(prepared.evicted), transport=completed_transport,
                    request_ref={"runId": str(usage_context.run_id), "modelRequest": cache_model_request}
                    if usage_context.run_id and cache_model_request is not None else None,
                )
                if replayed_thinking_blocks is not None:
                    diagnostic["replayedThinkingBlocks"] = replayed_thinking_blocks
                result.cache_diagnostic.update(diagnostic)
            result.provider_data["output_budget"] = output_budget
            if turn_state is not None:
                turn_state.chat_usage = ChatUsageSample.record(
                    prepared.usage_history, prepared.estimated_input_tokens, result.usage.get("input_tokens"),
                )
            if request.reasoning_configuration is not None:
                result.provider_data["reasoning_configuration"] = request.reasoning_configuration
            try:
                if delta_restorer is not None and on_delta is not None:
                    if remaining := delta_restorer.flush():
                        await on_delta(remaining)
                    await publish_warning()
                if on_reasoning is not None:
                    for kind, restorer in reasoning_restorers.items():
                        if remaining := restorer.flush():
                            await on_reasoning(remaining, kind)
                        await publish_warning()
                if pseudonymizer is not None:
                    result.content = pseudonymizer.restore_text(
                        result.content,
                        unknown_marker_replacement=_UNKNOWN_MARKER_REPLACEMENT,
                        on_unknown_marker=note_unknown_marker,
                    )
                    for call_number, call in enumerate(result.tool_calls, start=1):
                        try:
                            call.arguments = pseudonymizer.restore_value(call.arguments)
                        except UnresolvedPrivacyPlaceholder as exc:
                            raise UnresolvedToolPlaceholder(call_number=call_number, reason=exc.reason) from exc
                    if result.reasoning is not None:
                        result.reasoning.text = pseudonymizer.restore_text(
                            result.reasoning.text,
                            unknown_marker_replacement=_UNKNOWN_MARKER_REPLACEMENT,
                            on_unknown_marker=note_unknown_marker,
                        )
                    await publish_warning()
                    for fields in _REPLAY_FIELDS.values():
                        for key in fields:
                            if "pseudonymizationKey" not in request.continuation_scope or key not in _REPLAY_FIELDS[api_type]:
                                result.provider_data.pop(key, None)
                    if items := result.provider_data.get("responses_output_items"):
                        # Rebuild visible messages and tool calls through the usual policy and privacy path.
                        result.provider_data["responses_output_items"] = reasoning_items(items, protected=True)
            except PseudonymizationError as exc:
                raise _pseudonymization_provider_error(exc) from exc
            if request.responses_reasoning_rejected:
                result.provider_data["responses_reasoning_rejected_for"] = request.model
            if (
                request.responses_reasoning_rejected
                or result.provider_data.get("responses_output_items")
                or result.provider_data.get("responses_phase")
                or result.provider_data.get("chat_reasoning_details")
                or result.provider_data.get("chat_reasoning_content")
                or result.provider_data.get(anthropic.REPLAY_KEY)
            ):
                result.provider_data["continuation_scope"] = request.continuation_scope
            return result

        codex_turn = bool(adapter.codex_auth and turn_state is not None and request.stream and request.prompt_cache_key)

        def can_retry() -> bool:
            return not stream_started or bool(
                (request.responses_websocket_attempt or codex_turn)
                and on_retry and usage_context and usage_context.purpose == "chat"
                and can_retry_stream and can_retry_stream()
            )

        tool_signaled = False

        def signal_tool() -> None:
            nonlocal tool_signaled
            tool_signaled = True
            if on_tool_signal is not None:
                on_tool_signal()

        credential = await _provider_credential(db, provider)
        payload = {} if adapter.codex_auth else _api_key_payload(credential)
        if eval_api_key is not None and (
            prepared_request is None or usage_context is not None
            or adapter.adapter_type != "openai-compatible" or provider.credential_id is not None
        ):
            raise RuntimeError("Evaluation credentials require a standalone prepared OpenAI-compatible request")
        operation = await adapter.operation(
            _adapter_runtime(),
            db,
            provider,
            credential,
            eval_api_key if eval_api_key is not None else payload.get("api_key"),
            api_type,
            request,
            delta_callback,
            reasoning_callback,
        )
        if before_transport is not None:
            await before_transport()
        if chat is not None and not chat.committed:
            raise RuntimeError("Chat dispatch did not commit context")

        attempt = 0
        failed_attempt: dict | None = None
        abort_reason = "nonRetryableError"

        def emit_failed_attempt(decision: str, reason: str) -> None:
            nonlocal failed_attempt
            if failed_attempt is None or on_transport_event is None:
                return
            failed_attempt.update(retryDecision=decision, retryReason=reason)
            if decision == "fallback":
                failed_attempt["fallbackTransport"] = "http"
            on_transport_event("model.transportFailed", failed_attempt)
            failed_attempt = None

        def record_retry_decision(decision: str, reason: str) -> None:
            nonlocal abort_reason
            if decision == "abort":
                # The caller can still retry without rejected encrypted reasoning.
                abort_reason = reason
            else:
                emit_failed_attempt(decision, reason)

        async def accounted_operation() -> ProviderResult:
            nonlocal stream_started, tool_signaled, delta_restorer, attempt, failed_attempt, abort_reason
            nonlocal completed_transport, snapshot, receipts
            attempt += 1
            snapshot = None
            receipts = ()
            abort_reason = "nonRetryableError"
            stream_started = False
            request.responses_websocket_attempt = False
            tool_signaled = False
            reasoning_restorers.clear()
            if pseudonymizer is not None and on_delta is not None:
                delta_restorer = StreamingPseudonymRestorer(
                    pseudonymizer, unknown_marker_replacement=_UNKNOWN_MARKER_REPLACEMENT,
                    on_unknown_marker=note_unknown_marker,
                )
            attempt_id = await _start_usage(usage_context, provider, model)
            diagnostic = {"attempt": attempt} if details else None
            request.transport_diagnostic = diagnostic
            request.observe_body = observe_body
            request.on_tool_signal = signal_tool
            started_at = time.monotonic()
            try:
                result = await operation()
                result.validate_tool_calls()
            except Exception as exc:
                if diagnostic is not None and ("transport" in diagnostic or isinstance(exc, (ProviderError, httpx.RequestError))):
                    if isinstance(exc, ProviderError):
                        diagnostic["errorCode"] = exc.public_code
                        diagnostic.update(exc.provider_error_diagnostic)
                        if exc.status_code is not None:
                            diagnostic.setdefault("statusCode", exc.status_code)
                        if exc.retry_after is not None:
                            diagnostic["retryAfterSeconds"] = exc.retry_after
                    transport_error = exc if isinstance(exc, httpx.RequestError) else exc.__cause__
                    if isinstance(transport_error, httpx.RequestError):
                        diagnostic.setdefault("errorCode", _codex_http_error_code(transport_error) if codex_turn else "provider.unavailable")
                        diagnostic.setdefault("transport", "http")
                        if isinstance(transport_error, (httpx.ConnectError, httpx.ConnectTimeout)):
                            diagnostic["stage"] = "connect"
                        elif isinstance(transport_error, (httpx.WriteError, httpx.WriteTimeout)):
                            diagnostic["stage"] = "send"
                        elif isinstance(transport_error, (httpx.ReadError, httpx.ReadTimeout)):
                            diagnostic["stage"] = "receive"
                    diagnostic.setdefault("exceptionClass", type(exc.__cause__ or exc).__name__)
                    diagnostic.setdefault("responseStarted", stream_started or tool_signaled)
                    diagnostic["elapsedMs"] = round((time.monotonic() - started_at) * 1000)
                    failed_attempt = diagnostic
                if attempt_id is not None:
                    await _record_attempt(attempt_id, {}, status="failed")
                raise
            finally:
                request.transport_diagnostic = None
                request.observe_body = None
                request.on_tool_signal = None
            completed_transport = diagnostic
            if snapshot is not None and diagnostic and (difference := diagnostic.get("outputDifference")):
                cache_diagnostics.note_argument_preparation(difference, prepared._inputs.messages, request.messages)
            if result.tool_calls and on_tool_signal is not None:
                on_tool_signal()
            if attempt > 1 and diagnostic is not None and on_transport_event:
                on_transport_event("model.transportRecovered", diagnostic)
            elif diagnostic is not None and on_transport_event and "inputMode" in diagnostic:
                on_transport_event("model.transportCompleted", diagnostic)
            if attempt_id is not None:
                await _record_attempt(attempt_id, result.usage, status="completed", reported_usage=result.reported_usage)
            return result

        async def run_attempts() -> ProviderResult:
            return await _with_retries(
                accounted_operation, can_retry, on_retry, codex_turn=codex_turn,
                used_responses_websocket=lambda: request.responses_websocket_attempt,
                on_decision=record_retry_decision if on_transport_event else None,
                can_retry_unclassified_socket=lambda: attempt == 1 and not tool_signaled,
            )

        try:
            result = await run_attempts()
        except ProviderError as exc:
            if api_type != "responses" or exc.code != "provider.invalidEncryptedContent" or stream_started or tool_signaled:
                raise
            if request.responses_reasoning_rejected or not any(
                reasoning_items(data.get("responses_output_items"))
                for message in request.messages if (data := replay_data(message, request.continuation_scope))
            ):
                raise
            request.responses_reasoning_rejected = True
            logger.info("Retrying Responses request after encrypted reasoning was rejected")
            emit_failed_attempt("retry", "withoutEncryptedReasoning")
            result = await run_attempts()
            key = (json.dumps(request.continuation_scope, sort_keys=True), request.model, request.prompt_cache_key)
            _rejected_responses_reasoning[key] = None
            _rejected_responses_reasoning.move_to_end(key)
            if len(_rejected_responses_reasoning) > 256:
                _rejected_responses_reasoning.popitem(last=False)
        finally:
            emit_failed_attempt("abort", abort_reason)
        return await finalize(result)

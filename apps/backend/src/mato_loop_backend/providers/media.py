from __future__ import annotations

import asyncio
import math
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass, field, replace
from io import BytesIO
from typing import Any
from uuid import UUID, uuid4

import httpx
from PIL import Image, ImageOps
from pydantic import HttpUrl, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.media.attachments import AttachmentError, image_mime_type, validate_image
from mato_loop_backend.models import Credential
from mato_loop_backend.privacy import PseudonymizationError, RequestPseudonymizer
from mato_loop_backend.providers import azure_speech, lemonade, openai_images
from mato_loop_backend.providers.base import (
    MAX_PROVIDER_IMAGE_BYTES,
    ProviderError,
    VideoGenerationRequest,
)
from mato_loop_backend.providers.codex import images as codex_images
from mato_loop_backend.providers.codex.auth import refresh_codex_credential
from mato_loop_backend.providers.codex.oauth import CODEX_IMAGE_MODEL_ID
from mato_loop_backend.providers.minimax import video as minimax_video
from mato_loop_backend.providers.minimax.models import (
    IMAGE_TIMEOUT,
    MEDIA_MODELS,
    OPENAI_BASE_URL,
    VIDEO_MODELS,
    is_minimax,
)
from mato_loop_backend.security import load_credential, read_credential
from mato_loop_backend.settings import (
    AiSettings,
    load_effective_ai,
)
from mato_loop_backend.settings.language import preferred_language
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    TrustLevel,
    effective_model_pseudonymization,
    effective_model_trust,
)

_SIZE_PATTERN = re.compile(r"^[1-9][0-9]{1,3}x[1-9][0-9]{1,3}$")
_LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_VOICE_MEDIA_TIMEOUT = 60.0
_MAX_VOICE_PCM_BYTES = 24_000 * 2 * 120
_VOICE_PCM_CHUNK_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class MediaResult:
    data: bytes
    mime_type: str
    filename: str
    metadata: dict[str, Any] = field(default_factory=dict)
    trust_level: TrustLevel | None = None


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResolvedMediaModel:
    provider: LlmProviderConfig
    model: ModelConfig
    base_url: str
    api_key: str | None
    credential: Credential | None = None
    default_speech_voice: str | None = None


@dataclass(frozen=True, slots=True)
class ImageGenerationRequest:
    prompt: str
    size: str | None
    steps: int | None
    cfg_scale: float | None
    seed: int | None
    timeout: float


@dataclass(frozen=True, slots=True)
class ImageEditRequest:
    prompt: str
    images: tuple[tuple[bytes, str], ...]
    timeout: float


_DEFAULT_FIELDS = {
    ModelCapability.VIDEO_GENERATION: "video_generation_model_id",
    ModelCapability.IMAGE_GENERATION: "image_generation_model_id",
    ModelCapability.IMAGE_EDITING: "image_editing_model_id",
    ModelCapability.SPEECH_GENERATION: "speech_generation_model_id",
    ModelCapability.AUDIO_GENERATION: "audio_generation_model_id",
    ModelCapability.AUDIO_TRANSCRIPTION: "audio_transcription_model_id",
}

_ADAPTER_CAPABILITIES = {
    "openai-compatible": frozenset(
        {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}
    ),
    "azure-speech": frozenset({
        ModelCapability.AUDIO_TRANSCRIPTION, ModelCapability.SPEECH_GENERATION,
    }),
    "lemonade": frozenset(
        {
            ModelCapability.IMAGE_GENERATION,
            ModelCapability.IMAGE_EDITING,
            ModelCapability.SPEECH_GENERATION,
            ModelCapability.AUDIO_GENERATION,
            ModelCapability.AUDIO_TRANSCRIPTION,
        }
    ),
    "openai-codex": frozenset(
        {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}
    ),
}


def _media_target(
    settings: AiSettings,
    capability: ModelCapability,
    model_id: UUID | None,
) -> tuple[LlmProviderConfig, ModelConfig] | None:
    model = next((item for item in settings.models if item.id == model_id), None)
    provider = (
        next((item for item in settings.providers if item.id == model.provider_id), None)
        if model is not None
        else None
    )
    if (
        model is None
        or provider is None
        or not model.enabled
        or not provider.enabled
        or model.availability != ModelAvailability.AVAILABLE
        or capability not in model.capabilities
        or (
            provider.adapter_type == "azure-speech"
            and (
                provider.credential_id is None
                or model.model_id != {
                    ModelCapability.AUDIO_TRANSCRIPTION: azure_speech.MODEL_ID,
                    ModelCapability.SPEECH_GENERATION: azure_speech.SPEECH_MODEL_ID,
                }.get(capability)
            )
        )
        or (
            provider.adapter_type == "openai-codex"
            and (
                provider.credential_id is None
                or model.model_id != CODEX_IMAGE_MODEL_ID
            )
        )
    ):
        return None
    if is_minimax(provider):
        if provider.credential_id is None or capability not in MEDIA_MODELS.get(model.model_id, ()):
            return None
    elif capability not in _ADAPTER_CAPABILITIES.get(provider.adapter_type, ()):
        return None
    return provider, model


def _default_model_id(settings: AiSettings, capability: ModelCapability) -> UUID | None:
    field_name = _DEFAULT_FIELDS.get(capability)
    model_id = getattr(settings, field_name) if field_name is not None else None
    if capability == ModelCapability.IMAGE_EDITING and model_id is None:
        return settings.image_generation_model_id
    return model_id


def resolve_media_target(
    settings: AiSettings,
    capability: ModelCapability,
    *,
    active_model_id: UUID | None = None,
) -> tuple[LlmProviderConfig, ModelConfig] | None:
    active = next((item for item in settings.models if item.id == active_model_id), None)
    if target := _media_target(settings, capability, active_model_id):
        return target
    if active is not None and capability in {
        ModelCapability.IMAGE_GENERATION,
        ModelCapability.IMAGE_EDITING,
    }:
        native = next(
            (
                item
                for item in settings.models
                if item.provider_id == active.provider_id
                and item.discovery_metadata.get("native_for_chat_provider") is True
                and _media_target(settings, capability, item.id) is not None
            ),
            None,
        )
        if native is not None:
            return _media_target(settings, capability, native.id)
    return _media_target(settings, capability, _default_model_id(settings, capability))


def media_model_available(
    settings: AiSettings,
    capability: ModelCapability,
    model_id: UUID | None = None,
) -> bool:
    candidate_id = model_id if model_id is not None else (
        _default_model_id(settings, capability)
    )
    return _media_target(settings, capability, candidate_id) is not None


def available_media_capabilities(
    settings: AiSettings, *, active_model_id: UUID | None = None
) -> set[ModelCapability]:
    return {
        capability
        for capability in _DEFAULT_FIELDS
        if resolve_media_target(
            settings, capability, active_model_id=active_model_id
        )
    }


def _require_text(value: str, *, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ProviderError("Invalid media request", code="provider.configurationInvalid")
    return value


def voice_target_supports(
    model: ModelConfig, provider: LlmProviderConfig, capability: ModelCapability,
) -> bool:
    if (
        model.provider_id != provider.id
        or not model.enabled
        or not provider.enabled
        or model.availability != ModelAvailability.AVAILABLE
        or capability not in model.capabilities
    ):
        return False
    if provider.adapter_type == "azure-speech":
        return provider.credential_id is not None and model.model_id == {
            ModelCapability.AUDIO_TRANSCRIPTION: azure_speech.MODEL_ID,
            ModelCapability.SPEECH_GENERATION: azure_speech.SPEECH_MODEL_ID,
        }.get(capability)
    return (provider.adapter_type, capability) in {
        ("lemonade", ModelCapability.AUDIO_TRANSCRIPTION),
        ("openai-compatible", ModelCapability.SPEECH_GENERATION),
    }


def _voice_target_unavailable() -> ProviderError:
    return ProviderError("Voice media target is unavailable", code="provider.modelCapabilityUnavailable")


async def resolve_voice_media(
    db: AsyncSession, model: ModelConfig, provider: LlmProviderConfig,
) -> ResolvedMediaModel:
    """Resolve credentials only for the selected realtime media target."""
    if not any(voice_target_supports(model, provider, capability) for capability in (
        ModelCapability.AUDIO_TRANSCRIPTION, ModelCapability.SPEECH_GENERATION,
    )):
        raise _voice_target_unavailable()
    resolved = await MediaService._resolve_target(db, model, provider)
    endpoint = _voice_media_endpoint(resolved.base_url, provider.adapter_type)
    return replace(resolved, base_url=endpoint)


def _voice_media_endpoint(base_url: str, adapter_type: str) -> str:
    try:
        if adapter_type == "azure-speech":
            return azure_speech.validate_endpoint(base_url)
        endpoint = TypeAdapter(HttpUrl).validate_python(base_url)
        if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise ValueError
    except ValueError:
        raise ProviderError(
            "Invalid voice media endpoint", code="provider.configurationInvalid",
        ) from None
    return str(endpoint).rstrip("/")


def _voice_timeout_error() -> ProviderError:
    return ProviderError(
        "Voice media request timed out", code="provider.timeout",
        params={"timeoutSeconds": _VOICE_MEDIA_TIMEOUT, "retryable": True},
    )


async def _transcribe(
    resolved: ResolvedMediaModel, audio: bytes, language: str | None, timeout: float,
    *, prompt: str | None = None,
) -> str:
    transcribe = (
        azure_speech.transcribe_audio
        if resolved.provider.adapter_type == "azure-speech"
        else lemonade.transcribe_audio
    )
    return await transcribe(
        base_url=resolved.base_url,
        api_key=resolved.api_key,
        model=resolved.model.model_id,
        audio=audio,
        language=language,
        timeout=timeout,
        **({"prompt": prompt} if prompt and resolved.provider.adapter_type == "lemonade" else {}),
    )


async def transcribe_voice_turn(
    target: ResolvedMediaModel, wav: bytes, *, language: str | None,
    prompt: str | None = None, force_pseudonymization: bool = False,
) -> str:
    if not voice_target_supports(target.model, target.provider, ModelCapability.AUDIO_TRANSCRIPTION):
        raise _voice_target_unavailable()
    if not isinstance(wav, bytes) or not wav or len(wav) > lemonade.MAX_AUDIO_BYTES:
        raise ProviderError("Invalid audio input", code="provider.configurationInvalid")
    endpoint = _voice_media_endpoint(target.base_url, target.provider.adapter_type)
    try:
        async with asyncio.timeout(_VOICE_MEDIA_TIMEOUT):
            if prompt:
                # Never teach Whisper to reproduce privacy placeholders.
                protected = await _protected_text(target.provider, target.model, prompt, force=force_pseudonymization)
                if protected != prompt:
                    prompt = None
            return await _transcribe(replace(target, base_url=endpoint), wav, language, _VOICE_MEDIA_TIMEOUT, prompt=prompt)
    except TimeoutError:
        raise _voice_timeout_error() from None
    except ProviderError as exc:
        raise exc from None
    except (UnicodeError, httpx.InvalidURL):
        raise ProviderError("Invalid transcription request", code="provider.configurationInvalid") from None


@asynccontextmanager
async def _open_compatible_pcm(
    target: ResolvedMediaModel, text: str, voice: str,
) -> AsyncIterator[httpx.Response]:
    headers = {"Accept": "application/octet-stream", "Accept-Encoding": "identity"}
    if target.api_key:
        headers["Authorization"] = f"Bearer {target.api_key}"
    async with httpx.AsyncClient(timeout=_VOICE_MEDIA_TIMEOUT, follow_redirects=False) as client:
        async with client.stream(
            "POST", f"{target.base_url}/audio/speech", headers=headers,
            json={"model": target.model.model_id, "input": text, "voice": voice, "response_format": "pcm"},
        ) as response:
            if not response.is_success:
                raise ProviderError("Speech provider request failed", status_code=response.status_code)
            yield response


def _check_pcm_headers(response: httpx.Response) -> None:
    content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    content_encoding = response.headers.get("content-encoding", "").strip().lower()
    if (
        content_encoding not in {"", "identity"}
        or content_type not in {"", "application/octet-stream", "audio/pcm", "audio/x-pcm", "audio/raw"}
    ):
        raise ProviderError("Speech provider returned invalid PCM", code="provider.invalidResponse")
    try:
        length = int(response.headers.get("content-length", ""))
    except ValueError:
        return
    if length > _MAX_VOICE_PCM_BYTES:
        raise ProviderError("Speech provider response is too large", code="provider.responseTooLarge")
    if length <= 0 or length % 2:
        raise ProviderError("Speech provider returned invalid PCM", code="provider.invalidResponse")


def speech_segments(text: str, limit: int = 480) -> Iterator[str]:
    """Split protected speech at sentence or word boundaries, not inside a marker."""
    start = 0
    while len(text) - start > limit:
        stop = start + limit
        boundary = max(text.rfind(mark, start, stop) for mark in (". ", "! ", "? ", "\n"))
        if boundary < start + limit // 2:
            boundary = text.rfind(" ", start, stop)
        end = boundary + 1 if boundary > start else stop
        if chunk := text[start:end].strip():
            yield chunk
        start = end
    if chunk := text[start:].strip():
        yield chunk


async def stream_voice_pcm(
    target: ResolvedMediaModel, text: str, voice: str, *, force_pseudonymization: bool = False,
    on_segment: Callable[[str], None] | None = None,
) -> AsyncIterator[bytes]:
    """Stream raw 24 kHz mono PCM16 LE, preserving sample boundaries."""
    if not voice_target_supports(target.model, target.provider, ModelCapability.SPEECH_GENERATION):
        raise _voice_target_unavailable()
    if not isinstance(text, str) or not text.strip():
        raise ProviderError("Invalid media request", code="provider.configurationInvalid")
    voice = _require_text(voice, max_length=500)
    target = replace(target, base_url=_voice_media_endpoint(target.base_url, target.provider.adapter_type))
    protected = await _protected_text(target.provider, target.model, text, force=force_pseudonymization)
    for segment in speech_segments(protected):
        async with aclosing(_stream_segment(target, segment, voice, on_segment)) as chunks:
            async for chunk in chunks:
                yield chunk


async def _stream_segment(
    target: ResolvedMediaModel, protected: str, voice: str, on_segment: Callable[[str], None] | None,
) -> AsyncIterator[bytes]:
    deadline = asyncio.get_running_loop().time() + _VOICE_MEDIA_TIMEOUT
    adapter_type = target.provider.adapter_type
    try:
        async with AsyncExitStack() as stack:
            # Do not keep a timeout context active while yielding to the caller.
            async with asyncio.timeout_at(deadline):
                request = (
                    azure_speech.open_speech_pcm(
                        base_url=target.base_url, api_key=target.api_key, model=target.model.model_id,
                        text=protected, voice=voice, timeout=_VOICE_MEDIA_TIMEOUT,
                    )
                    if adapter_type == "azure-speech"
                    else _open_compatible_pcm(target, protected, voice)
                )
                response = await stack.enter_async_context(request)
                if on_segment:
                    on_segment(protected)
                _check_pcm_headers(response)
            chunks = response.aiter_bytes()
            total = 0
            pending = b""
            checked_header = False
            while True:
                async with asyncio.timeout_at(deadline):
                    chunk = await anext(chunks, None)
                if chunk is None:
                    break
                total += len(chunk)
                if total > _MAX_VOICE_PCM_BYTES:
                    raise ProviderError(
                        "Speech provider response is too large", code="provider.responseTooLarge",
                    )
                # Check the first bytes even if a mislabeled WAV header is split across reads.
                chunk = pending + chunk
                if not checked_header:
                    if len(chunk) < 12:
                        pending = chunk
                        continue
                    if chunk.startswith((b"ID3", b"OggS", b"fLaC")) or (
                        chunk[:4] in {b"RIFF", b"RIFX", b"RF64"} and chunk[8:12] == b"WAVE"
                    ):
                        raise ProviderError(
                            "Speech provider returned encoded audio instead of PCM", code="provider.invalidResponse",
                        )
                    checked_header = True
                end = len(chunk) - len(chunk) % 2
                pending = chunk[end:]
                for start in range(0, end, _VOICE_PCM_CHUNK_BYTES):
                    yield chunk[start:min(start + _VOICE_PCM_CHUNK_BYTES, end)]
            if not total or len(pending) % 2:
                raise ProviderError("Speech provider returned invalid PCM", code="provider.invalidResponse")
            if pending:
                yield pending
    except (TimeoutError, httpx.TimeoutException):
        raise _voice_timeout_error() from None
    except ProviderError as exc:
        raise exc from None
    except httpx.RequestError:
        raise ProviderError("Speech provider is unavailable", code="provider.unavailable") from None
    except (UnicodeError, httpx.InvalidURL):
        raise ProviderError("Invalid speech request", code="provider.configurationInvalid") from None


def _optional_language(value: str | None) -> str | None:
    if value is not None and not _LANGUAGE_PATTERN.fullmatch(value):
        raise ProviderError("Invalid media request", code="provider.configurationInvalid")
    return value


def _optional_positive_number(
    value: float | int | None, *, maximum: float
) -> float | int | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        or value > maximum
    ):
        raise ProviderError("Invalid media request", code="provider.configurationInvalid")
    return value


async def _protected_text(
    provider: LlmProviderConfig, model: ModelConfig, value: str, *, force: bool = False,
) -> str:
    if not force and not effective_model_pseudonymization(provider, model):
        return value
    try:
        return await asyncio.to_thread(RequestPseudonymizer().protect_text, value)
    except PseudonymizationError as exc:
        raise ProviderError(
            "Media pseudonymization failed", code="privacy.pseudonymizationFailed"
        ) from exc


async def _generate_image_with_openai(
    _db: AsyncSession,
    resolved: ResolvedMediaModel,
    request: ImageGenerationRequest,
) -> tuple[bytes, dict[str, Any]]:
    minimax = is_minimax(resolved.provider)
    if minimax:
        if any(value is not None for value in (request.steps, request.cfg_scale, request.seed)):
            raise ProviderError("Unsupported image options", code="provider.configurationInvalid")
        if request.size:
            width, height = map(int, request.size.split("x"))
            if width * height < 655360 or max(width, height) > 3 * min(width, height):
                raise ProviderError("Invalid H3 image size", code="provider.configurationInvalid")
    return await openai_images.generate_image(
        base_url=resolved.base_url,
        api_key=resolved.api_key,
        model=resolved.model.model_id,
        prompt=request.prompt,
        size=request.size,
        steps=request.steps,
        cfg_scale=request.cfg_scale,
        seed=request.seed,
        send_response_format=minimax or resolved.provider.config.get("send_image_response_format", True),
        timeout=max(IMAGE_TIMEOUT, request.timeout) if minimax else request.timeout,
    )


async def _generate_image_with_codex(
    db: AsyncSession,
    resolved: ResolvedMediaModel,
    request: ImageGenerationRequest,
) -> tuple[bytes, dict[str, Any]]:
    if request.seed is not None:
        raise ProviderError(
            "Codex image generation does not support seeds",
            code="provider.configurationInvalid",
            params={"field": "seed"},
        )
    if resolved.credential is None:
        raise ProviderError(
            "ChatGPT Codex is not connected", code="provider.notConnected"
        )
    credential = await refresh_codex_credential(
        db, resolved.credential, owner_id=resolved.provider.owner_id
    )
    return await codex_images.generate_image(
        credential=credential,
        prompt=request.prompt,
        size=request.size,
        turn_id=str(uuid4()),
        timeout=request.timeout,
    )


async def _edit_image_with_codex(
    db: AsyncSession,
    resolved: ResolvedMediaModel,
    request: ImageEditRequest,
) -> tuple[bytes, dict[str, Any]]:
    if resolved.credential is None:
        raise ProviderError(
            "ChatGPT Codex is not connected", code="provider.notConnected"
        )
    credential = await refresh_codex_credential(
        db, resolved.credential, owner_id=resolved.provider.owner_id
    )
    return await codex_images.edit_image(
        credential=credential,
        images=request.images,
        prompt=request.prompt,
        turn_id=str(uuid4()),
        timeout=request.timeout,
    )


_ImageGenerator = Callable[
    [AsyncSession, ResolvedMediaModel, ImageGenerationRequest],
    Awaitable[tuple[bytes, dict[str, Any]]],
]
_IMAGE_GENERATORS: dict[str, _ImageGenerator] = {
    "lemonade": _generate_image_with_openai,
    "openai-compatible": _generate_image_with_openai,
    "openai-codex": _generate_image_with_codex,
}


def _validate_image_size(size: str | None) -> None:
    if size is None:
        return
    if not _SIZE_PATTERN.fullmatch(size):
        raise ProviderError("Invalid image size", code="provider.configurationInvalid")
    width, height = (int(item) for item in size.split("x", 1))
    if width > 4096 or height > 4096:
        raise ProviderError("Invalid image size", code="provider.configurationInvalid")


def _checked_trust(
    target: ResolvedMediaModel, expected_model_id: UUID | None, expected_trust_level: TrustLevel | None,
) -> TrustLevel:
    trust = effective_model_trust(target.provider, target.model)
    if ((expected_model_id is not None and target.model.id != expected_model_id)
            or (expected_trust_level is not None and trust != expected_trust_level)):
        raise ProviderError("Media target changed", code="provider.modelCapabilityUnavailable")
    return trust


def _generated_result(
    data: bytes, metadata: dict[str, Any], resolved: ResolvedMediaModel, trust: TrustLevel,
    mime_type: str,
) -> MediaResult:
    provider, model = resolved.provider, resolved.model
    metadata.update(
        providerAdapter=provider.adapter_type, providerName=provider.name,
        modelId=model.model_id, modelName=model.name or model.model_id, targetTrustLevel=trust.value,
    )
    extension = {
        "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif",
        "video/mp4": "mp4",
    }[mime_type]
    return MediaResult(data, mime_type, f"generated.{extension}", metadata, trust)


def _image_result(
    data: bytes,
    metadata: dict[str, Any],
    resolved: ResolvedMediaModel,
    trust_level: TrustLevel,
) -> MediaResult:
    metadata.pop("authorizationSourceAttachmentIds", None)
    metadata.pop("sourceAttachmentIds", None)
    mime_type = image_mime_type(data)
    if mime_type is None:
        raise ProviderError(
            "Provider returned an invalid image", code="provider.invalidResponse"
        )
    try:
        validate_image(data, mime_type)
    except AttachmentError as exc:
        raise ProviderError(
            "Provider returned an invalid image",
            code=(
                "provider.responseTooLarge"
                if exc.code == "attachment.tooLarge"
                else "provider.invalidResponse"
            ),
        ) from exc
    return _generated_result(data, metadata, resolved, trust_level, mime_type)


class MediaService:
    @staticmethod
    async def resolve_model(
        db: AsyncSession,
        capability: ModelCapability,
        *,
        active_model_id: UUID | None = None,
        user_id: UUID,
    ) -> ResolvedMediaModel:
        field_name = _DEFAULT_FIELDS.get(capability)
        if field_name is None:
            raise ProviderError(
                "Unsupported media capability", code="provider.modelCapabilityUnavailable"
            )
        settings = await load_effective_ai(db, user_id)
        target = resolve_media_target(
            settings, capability, active_model_id=active_model_id
        )
        if target is None:
            raise ProviderError(
                "No available default model for capability",
                code="provider.modelCapabilityUnavailable",
            )
        provider, model = target
        return await MediaService._resolve_target(
            db, model, provider, default_speech_voice=settings.speech_generation_voices.get(model.id),
        )

    @staticmethod
    async def _resolve_target(
        db: AsyncSession,
        model: ModelConfig,
        provider: LlmProviderConfig,
        *,
        default_speech_voice: str | None = None,
    ) -> ResolvedMediaModel:
        base_url = str(provider.config.get("base_url") or "").rstrip("/")
        if is_minimax(provider):
            # The chat protocol may use /anthropic/v1. Image endpoints never do.
            base_url = OPENAI_BASE_URL
        if provider.adapter_type in {"lemonade", "azure-speech"} and not base_url:
            raise ProviderError(
                "Provider base URL is missing", code="provider.configurationInvalid"
            )
        api_key = None
        credential = None
        if provider.credential_id:
            credential = await load_credential(
                db,
                provider.credential_id,
                owner_id=provider.owner_id,
                populate_existing=True,
            )
            if credential is None:
                raise ProviderError(
                    "Provider credential is missing", code="provider.configurationInvalid"
                )
            if provider.adapter_type != "openai-codex":
                try:
                    payload = read_credential(credential)
                except Exception as exc:
                    raise ProviderError(
                        "Provider credential is invalid", code="provider.configurationInvalid"
                    ) from exc
                value = payload.get("api_key")
                api_key = value if isinstance(value, str) and value else None
        return ResolvedMediaModel(
            provider,
            model,
            base_url,
            api_key,
            credential,
            default_speech_voice=default_speech_voice,
        )

    @staticmethod
    async def generate_video(
        resolved: ResolvedMediaModel, request: VideoGenerationRequest, *, task_id: str | None = None,
    ) -> MediaResult:
        provider, model = resolved.provider, resolved.model
        if not is_minimax(provider) or model.model_id not in VIDEO_MODELS or not resolved.api_key:
            raise ProviderError("Video target unavailable", code="provider.modelCapabilityUnavailable")
        trust = effective_model_trust(provider, model)
        protected = await _protected_text(provider, model, _require_text(request.prompt, max_length=50_000))
        data, metadata = await minimax_video.generate_video(
            request=replace(request, prompt=protected), model=model.model_id,
            task_id=task_id,
            api_key=resolved.api_key,
        )
        return _generated_result(data, metadata, resolved, trust, "video/mp4")

    @classmethod
    async def generate_image(
        cls,
        db: AsyncSession,
        *,
        prompt: str,
        size: str | None = None,
        steps: int | None = None,
        cfg_scale: float | None = None,
        seed: int | None = None,
        timeout: float = 300,
        active_model_id: UUID | None = None,
        expected_model_id: UUID | None = None,
        expected_trust_level: TrustLevel | None = None,
        user_id: UUID,
    ) -> MediaResult:
        prompt = _require_text(prompt, max_length=20_000)
        _validate_image_size(size)
        _optional_positive_number(steps, maximum=1_000)
        _optional_positive_number(cfg_scale, maximum=100)
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or seed < 0):
            raise ProviderError("Invalid image seed", code="provider.configurationInvalid")
        resolved = await cls.resolve_model(
            db,
            ModelCapability.IMAGE_GENERATION,
            active_model_id=active_model_id,
            user_id=user_id,
        )
        trust_level = _checked_trust(resolved, expected_model_id, expected_trust_level)
        protected = await _protected_text(resolved.provider, resolved.model, prompt)
        request = ImageGenerationRequest(
            protected, size, steps, cfg_scale, seed, timeout
        )
        generator = _IMAGE_GENERATORS.get(resolved.provider.adapter_type)
        if generator is None:
            raise ProviderError(
                "Image generation adapter is unavailable",
                code="provider.modelCapabilityUnavailable",
            )
        data, metadata = await generator(db, resolved, request)
        return _image_result(data, metadata, resolved, trust_level)

    @classmethod
    async def edit_image(
        cls,
        db: AsyncSession,
        *,
        prompt: str,
        images: tuple[tuple[bytes, str], ...],
        source_attachment_ids: tuple[UUID, ...] = (),
        timeout: float = 300,
        active_model_id: UUID | None = None,
        expected_model_id: UUID | None = None,
        expected_trust_level: TrustLevel | None = None,
        user_id: UUID,
    ) -> MediaResult:
        prompt = _require_text(prompt, max_length=20_000)
        if not 1 <= len(images) <= 5 or len(source_attachment_ids) > len(images):
            raise ProviderError(
                "Invalid image edit inputs", code="provider.configurationInvalid"
            )
        from mato_loop_backend.providers.service import normalize_provider_image

        total_bytes = normalized_bytes = 0
        normalized_images = []
        for data, mime_type in images:
            original_size = len(data)
            try:
                validated = validate_image(data, mime_type)
                if validated.mime_type not in {"image/png", "image/jpeg"}:
                    with Image.open(BytesIO(data)) as source:
                        buffer = BytesIO()
                        ImageOps.exif_transpose(source).convert("RGBA").save(buffer, format="PNG")
                    data = buffer.getvalue()
                    validated = validate_image(data, "image/png")
                normalized_data, normalized_mime_type = normalize_provider_image(
                    data, validated
                )
            except (AttachmentError, OSError, SyntaxError, ValueError) as exc:
                raise ProviderError(
                    "Invalid image edit input", code="provider.invalidResponse"
                ) from exc
            total_bytes += original_size
            normalized_bytes += len(normalized_data)
            normalized_images.append((normalized_data, normalized_mime_type))
        if max(total_bytes, normalized_bytes) > MAX_PROVIDER_IMAGE_BYTES:
            raise ProviderError(
                "Image edit inputs are too large", code="provider.responseTooLarge"
            )
        resolved = await cls.resolve_model(
            db,
            ModelCapability.IMAGE_EDITING,
            active_model_id=active_model_id,
            user_id=user_id,
        )
        trust_level = _checked_trust(resolved, expected_model_id, expected_trust_level)
        protected = await _protected_text(resolved.provider, resolved.model, prompt)
        request = ImageEditRequest(protected, tuple(normalized_images), timeout)
        if resolved.provider.adapter_type == "openai-codex":
            data, metadata = await _edit_image_with_codex(db, resolved, request)
        elif resolved.provider.adapter_type in {"lemonade", "openai-compatible"}:
            data, metadata = await openai_images.edit_image(
                base_url=resolved.base_url,
                api_key=resolved.api_key,
                model=resolved.model.model_id,
                prompt=request.prompt,
                images=request.images,
                timeout=max(IMAGE_TIMEOUT, request.timeout) if is_minimax(resolved.provider) else request.timeout,
            )
        else:
            raise ProviderError(
                "Image editing adapter is unavailable",
                code="provider.modelCapabilityUnavailable",
            )
        result = _image_result(data, metadata, resolved, trust_level)
        result.metadata["sourceAttachmentIds"] = [
            str(attachment_id) for attachment_id in source_attachment_ids
        ]
        return result

    @classmethod
    async def generate_speech(
        cls,
        db: AsyncSession,
        *,
        text: str,
        voice: str | None = None,
        speed: float = 1.0,
        timeout: float = 300,
        user_id: UUID,
    ) -> MediaResult:
        text = _require_text(text, max_length=100_000)
        if voice is not None:
            voice = _require_text(voice, max_length=500)
        _optional_positive_number(speed, maximum=4)
        resolved = await cls.resolve_model(
            db,
            ModelCapability.SPEECH_GENERATION,
            user_id=user_id,
        )
        protected = await _protected_text(resolved.provider, resolved.model, text)
        is_azure = resolved.provider.adapter_type == "azure-speech"
        generate = azure_speech.generate_speech if is_azure else lemonade.generate_speech
        data = await generate(
            base_url=resolved.base_url,
            api_key=resolved.api_key,
            model=resolved.model.model_id,
            text=protected,
            voice=voice or resolved.default_speech_voice or (
                azure_speech.DEFAULT_VOICE if is_azure else "shimmer"
            ),
            speed=speed,
            timeout=timeout,
        )
        return MediaResult(data, "audio/wav", "speech.wav")

    @classmethod
    async def generate_audio(
        cls,
        db: AsyncSession,
        *,
        prompt: str,
        lyrics: str | None = None,
        vocal_language: str | None = None,
        duration: float | None = None,
        steps: int | None = None,
        cfg: float | None = None,
        seed: int | None = None,
        timeout: float = 300,
        user_id: UUID,
    ) -> MediaResult:
        prompt = _require_text(prompt, max_length=20_000)
        if lyrics is not None and len(lyrics) > 100_000:
            raise ProviderError("Invalid lyrics", code="provider.configurationInvalid")
        vocal_language = _optional_language(vocal_language)
        _optional_positive_number(duration, maximum=3_600)
        _optional_positive_number(steps, maximum=1_000)
        _optional_positive_number(cfg, maximum=100)
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or seed < 0):
            raise ProviderError("Invalid audio seed", code="provider.configurationInvalid")
        resolved = await cls.resolve_model(
            db,
            ModelCapability.AUDIO_GENERATION,
            user_id=user_id,
        )
        protected_prompt = await _protected_text(resolved.provider, resolved.model, prompt)
        protected_lyrics = (
            await _protected_text(resolved.provider, resolved.model, lyrics)
            if lyrics
            else lyrics
        )
        data = await lemonade.generate_audio(
            base_url=resolved.base_url,
            api_key=resolved.api_key,
            model=resolved.model.model_id,
            prompt=protected_prompt,
            lyrics=protected_lyrics,
            vocal_language=vocal_language,
            duration=duration,
            steps=steps,
            cfg=cfg,
            seed=seed,
            timeout=timeout,
        )
        return MediaResult(data, "audio/wav", "generated.wav")

    @classmethod
    async def transcribe_audio(
        cls,
        db: AsyncSession,
        *,
        audio: bytes,
        language: str | None = None,
        timeout: float = 300,
        active_model_id: UUID | None = None,
        expected_model_id: UUID | None = None,
        expected_trust_level: TrustLevel | None = None,
        user_id: UUID,
    ) -> TranscriptionResult:
        if not isinstance(audio, bytes) or not audio or len(audio) > lemonade.MAX_AUDIO_BYTES:
            raise ProviderError("Invalid audio input", code="provider.configurationInvalid")
        language = _optional_language(language)
        if language is None:
            language = await preferred_language(db, user_id)
        resolved = await cls.resolve_model(
            db,
            ModelCapability.AUDIO_TRANSCRIPTION,
            active_model_id=active_model_id,
            user_id=user_id,
        )
        if (
            (expected_model_id is not None and resolved.model.id != expected_model_id)
            or (expected_trust_level is not None
                and effective_model_trust(resolved.provider, resolved.model) != expected_trust_level)
        ):
            raise ProviderError(
                "Audio transcription target changed", code="provider.modelCapabilityUnavailable",
            )
        await db.commit()
        text = await _transcribe(resolved, audio, language, timeout)
        return TranscriptionResult(text)

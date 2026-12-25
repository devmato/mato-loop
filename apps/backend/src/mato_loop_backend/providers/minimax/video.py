"""MiniMax H3 video generation. Only a new task may submit a billable POST."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ValidationError

from mato_loop_backend.media.attachments import AttachmentError, validate_image
from mato_loop_backend.media.video_processing import (
    MAX_VIDEO_BYTES,
    VideoProcessingError,
    VideoProcessingTimeout,
    probe_video,
)
from mato_loop_backend.providers.base import ProviderError, VideoGenerationRequest, VideoPending
from mato_loop_backend.providers.minimax.models import API_HOST, API_ORIGIN, VIDEO_MODELS
from mato_loop_backend.web.fetch import WebFetchError, request_web_bytes

_API = f"{API_ORIGIN}/v2"
_TASK_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_RATIOS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
_USAGE_LIMITS = {"total_seconds": 30, "input_seconds": 15, "output_seconds": 15, "input_image_count": 2}
_MAX_REQUEST_BYTES = 64 * 1024 * 1024
_MAX_JSON_BYTES = 64 * 1024


def _hide_task_url(record: logging.LogRecord) -> bool:
    # Keep provider task handles out of httpx INFO request logs.
    return not any(
        isinstance(arg, httpx.URL)
        and arg.host == API_HOST
        and arg.path.startswith("/v2/query/video_generation/")
        for arg in (record.args if isinstance(record.args, tuple) else ())
    )


logging.getLogger("httpx").addFilter(_hide_task_url)


class _Created(BaseModel):
    task_id: str


class _Task(BaseModel):
    id: str | None = None
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    content: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None

    def metadata(self) -> dict[str, Any]:
        usage = self.usage or {}
        safe = {
            key: value
            for key, limit in _USAGE_LIMITS.items()
            if type(value := usage.get(key)) is int and 0 <= value <= limit
        }
        return {"usage": safe} if safe else {}


class _Query(BaseModel):
    task: _Task


def _invalid_request() -> ProviderError:
    return ProviderError("Invalid video generation parameters", code="provider.configurationInvalid")


def _invalid_response() -> ProviderError:
    return ProviderError("Invalid video provider response", code="provider.invalidResponse")


def _request_body(model: str, request: VideoGenerationRequest) -> bytes:
    limits = VIDEO_MODELS.get(model)
    if (
        limits is None or request.resolution not in limits.resolutions
        or type(request.duration) is not int or not limits.min_seconds <= request.duration <= 15
        or not request.prompt.strip() or len(request.prompt) > limits.prompt_chars
        or not isinstance(request.generate_audio, bool) or request.aspect_ratio not in _RATIOS
    ):
        raise _invalid_request()

    content: list[dict[str, Any]] = [{"type": "text", "text": request.prompt}]
    for role, frame in (("first_frame", request.first_frame), ("last_frame", request.last_frame)):
        if frame is None:
            continue
        data, mime = frame
        try:
            image = validate_image(data, mime, max_bytes=30 * 1024 * 1024)
        except AttachmentError:
            raise _invalid_request() from None
        if not (
            256 <= image.width <= 5760
            and 256 <= image.height <= 5760
            and 0.4 <= image.width / image.height <= 2.5
        ):
            raise _invalid_request()
        url = f"data:{image.mime_type};base64,{base64.b64encode(data).decode('ascii')}"
        content.append({"type": "image_url", "role": role, "image_url": {"url": url}})
    body = json.dumps(
        {
            "model": model,
            "content": content,
            "resolution": request.resolution,
            "duration": request.duration,
            "ratio": "adaptive" if len(content) > 1 else request.aspect_ratio,
            "generate_audio": request.generate_audio,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    if len(body) > _MAX_REQUEST_BYTES:
        raise _invalid_request()
    return body


async def _api_request(client: httpx.AsyncClient, path: str, body: bytes | None = None) -> bytearray:
    method = "POST" if body is not None else "GET"
    async with client.stream(method, f"{_API}/{path}", content=body) as response:
        if not response.is_success:
            raise ProviderError("Video request failed", status_code=response.status_code,
                                code="provider.paymentRequired" if response.status_code == 402 else None)
        result = bytearray()
        async for chunk in response.aiter_bytes():
            if len(result) + len(chunk) > _MAX_JSON_BYTES:
                raise ProviderError("Video response is too large", code="provider.responseTooLarge")
            result.extend(chunk)
        return result


async def _require_https(url: str) -> None:
    if not url.lower().startswith("https://"):
        raise _invalid_response()


def _transient(status: object) -> bool:
    return isinstance(status, int) and (status in (408, 425, 429) or 500 <= status < 600)


async def _download(url: str, timeout: float, task_id: str) -> bytes:
    # Separate credential-free transport pins public DNS results and checks every redirect.
    try:
        result = await request_web_bytes(
            url,
            accept="video/mp4",
            timeout=min(120, max(1, timeout)),
            public_addresses_only=True,
            authorize_url=_require_https,
            max_response_bytes=MAX_VIDEO_BYTES,
        )
        info = await asyncio.to_thread(probe_video, result.data)
    except WebFetchError as exc:
        if exc.code == "webfetch.responseTooLarge":
            raise ProviderError("Video is too large", code="provider.responseTooLarge") from None
        if exc.code == "webfetch.timeout":
            raise VideoPending(task_id) from None
        # A fresh query can renew an expired signed URL.
        status = (exc.params or {}).get("statusCode")
        if exc.code in {"webfetch.connectionFailed", "webfetch.dnsFailed"} or (
            exc.code == "webfetch.requestFailed" and (status in (401, 403, 404, 410) or _transient(status))
        ):
            raise VideoPending(task_id, code="provider.unavailable") from None
        raise _invalid_response() from None
    except VideoProcessingTimeout:
        raise VideoPending(task_id) from None
    except VideoProcessingError:
        raise _invalid_response() from None
    if info.format != "mp4":
        raise _invalid_response()
    return result.data


async def generate_video(
    *,
    api_key: str,
    model: str,
    request: VideoGenerationRequest,
    task_id: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    timeout = request.timeout
    submitting = False
    if not api_key.strip() or not math.isfinite(timeout) or timeout <= 0:
        raise _invalid_request()
    if task_id is not None and not _TASK_ID.fullmatch(task_id):
        raise _invalid_request()
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        async with asyncio.timeout(timeout), httpx.AsyncClient(
            headers=headers, timeout=timeout, trust_env=False, follow_redirects=False
        ) as client:
            if task_id is None:
                body = await asyncio.to_thread(_request_body, model, request)
                submitting = True
                created = _Created.model_validate_json(
                    await _api_request(client, "video_generation", body)
                )
                del body
                if not _TASK_ID.fullmatch(created.task_id):
                    raise _invalid_response()
                task_id = created.task_id
                submitting = False
                await asyncio.sleep(10)
            while True:
                raw = await _api_request(client, f"query/video_generation/{task_id}")
                task = _Query.model_validate_json(raw).task
                if task.id is not None and task.id != task_id:
                    raise _invalid_response()
                if task.status in ("failed", "cancelled"):
                    raise ProviderError("Video generation failed", code="provider.requestFailed")
                if task.status == "succeeded":
                    url = (task.content or {}).get("url")
                    if not isinstance(url, str) or not url:
                        raise _invalid_response()
                    return await _download(url, timeout, task_id), task.metadata()
                await asyncio.sleep(10)
    except (TimeoutError, httpx.RequestError) as exc:
        code = "provider.timeout" if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else "provider.unavailable"
        if task_id is not None:
            raise VideoPending(task_id, code=code) from None
        error = ProviderError("Video request failed", code=code)
    except ProviderError as exc:
        if task_id is not None and _transient(exc.status_code):
            raise VideoPending(task_id, code=exc.public_code) from None
        if not submitting or (exc.status_code is not None and not _transient(exc.status_code)):
            raise
        error = exc
    except (ValidationError, httpx.InvalidURL, UnicodeError):
        error = _invalid_response()
    if submitting:
        error.params = {
            "retryable": False,
            "hint": "Video submission unconfirmed. It may already be billed. Do not resubmit. Ask the user to check the provider.",
        }
    raise error from None

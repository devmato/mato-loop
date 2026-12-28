"""Shared preview validation and owner-bound personal downloads."""

import asyncio
import hashlib
from pathlib import PurePosixPath
from urllib.parse import quote
from uuid import UUID

from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.files.vfs import MAX_VFS_BYTES, VFS, StorageSettings
from mato_loop_backend.integrations.openscad.adapter import validate_binary_stl
from mato_loop_backend.media.attachments import AttachmentError, image_mime_type, validate_image
from mato_loop_backend.media.svg import validate_svg
from mato_loop_backend.settings import InstanceLimits, SettingsStore

IMAGE_SUFFIXES = {".gif", ".jpeg", ".jpg", ".png", ".webp"}
MARKDOWN_SUFFIXES = {".md", ".markdown"}
AUDIO_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".opus": "audio/ogg",
}
FILE_RESPONSE_HEADERS = {
    "Cache-Control": "private, no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "sandbox; default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
}
SVG_RESPONSE_HEADERS = {
    **FILE_RESPONSE_HEADERS,
    "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
}


async def bound_tree(db: AsyncSession, user_id: UUID, binding: str) -> VFS:
    settings = await SettingsStore.load(db, StorageSettings, user_id=user_id)
    if binding != settings.binding(user_id):
        raise ApiError(409, "file.changed")
    return VFS(db, user_id, settings, await SettingsStore.load(db, InstanceLimits))


async def personal_download(tree: VFS, path: str) -> Response:
    data = await tree.read(path, MAX_VFS_BYTES)
    headers = {
        **FILE_RESPONSE_HEADERS,
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(PurePosixPath(path).name, safe=""),
    }
    return Response(data, headers=headers, media_type="application/octet-stream")


async def preview_bytes(
    data: bytes, suffix: str, image_preview_bytes: int, text_preview_bytes: int
) -> dict:
    if suffix == ".pdf":
        return {"kind": "pdf", "mimeType": "application/pdf"} if b"%PDF-" in data[:1_024] else {"kind": "none", "reason": "invalidPdf"}
    if suffix in AUDIO_MIME_TYPES:
        return {"kind": "audio", "mimeType": AUDIO_MIME_TYPES[suffix]}
    if suffix == ".stl":
        try:
            await asyncio.to_thread(validate_binary_stl, data)
        except ValueError:
            return {"kind": "none", "reason": "unsupported"}
        return {"kind": "stl", "mimeType": "model/stl"}
    mime_type = image_mime_type(data)
    if mime_type is not None:
        if len(data) > image_preview_bytes:
            return {"kind": "none", "reason": "tooLarge"}
        try:
            validated = await asyncio.to_thread(
                validate_image, data, mime_type, max_bytes=image_preview_bytes
            )
        except AttachmentError:
            return {"kind": "none", "reason": "invalidImage"}
        return {
            "kind": "image",
            "mimeType": validated.mime_type,
            "width": validated.width,
            "height": validated.height,
        }
    if suffix == ".svg":
        try:
            await asyncio.to_thread(validate_svg, data)
        except ValueError as exc:
            return {"kind": "none", "reason": str(exc)}
        return {"kind": "image", "mimeType": "image/svg+xml"}
    if suffix in IMAGE_SUFFIXES:
        return {"kind": "none", "reason": "invalidImage"}
    if len(data) > text_preview_bytes:
        return {"kind": "none", "reason": "tooLarge"}
    try:
        content = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return {"kind": "none", "reason": "unsupported"}
    if "\0" in content:
        return {"kind": "none", "reason": "unsupported"}
    return {
        "kind": "openscad" if suffix == ".scad" else "markdown" if suffix in MARKDOWN_SUFFIXES else "text",
        "content": content,
        "encoding": "utf-8",
        "revision": hashlib.sha256(data).hexdigest(),
    }

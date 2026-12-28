from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from dataclasses import dataclass
from types import SimpleNamespace

import mato_loop_backend.files.access as files_access
import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.files.adapters import StorageAdapter
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.media.attachments import (
    AttachmentService,
    image_mime_type,
    validate_image,
)
from mato_loop_backend.models import MessageAttachment
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.arguments import FileReference
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolResult


@dataclass(frozen=True)
class MediaFile:
    path: str
    data: bytes
    mime_type: str
    sha256: str
    trust_level: TrustLevel
    attachment: MessageAttachment | SimpleNamespace | None


async def read_media_file(
    reference: FileReference, context: ToolContext, *, kind: str, limit: int,
) -> MediaFile | ToolResult:
    if files_access.delegated_session_files(context, reference.root):
        return ToolResult.error("tool.unavailable")
    source = await files_access.bind_input(
        context, reference.root, reference.path,
        action_kind=context.tool_call.name, action_label="Mediendatei lesen",
    )
    if not await tools_access.allow(context, source.request):
        return ToolResult.error("permission.denied")
    await source.recheck(context)
    return await load_authorized_media(
        context, context.root_files, reference.root, source.path, kinds={kind}, limit=limit,
        store=source.tree if source.personal else None,
    )


async def load_authorized_media(
    context: ToolContext, root_files: RootFileService, root: str, path: str, *, kinds: set[str], limit: int,
    store: StorageAdapter | None = None,
) -> MediaFile | ToolResult:
    """Validate media after the caller has authorized this exact root and path."""
    attachment = (
        await AttachmentService(run_id=context.run_id).resolve_path(context.db, root_files, path)
        if root == "session" and store is None else None
    )
    if attachment is not None:
        if (attachment.metadata_json or {}).get("protectedInput") is True:
            return ToolResult.error("permission.denied")
        if attachment.processing_status != "ready" or attachment.kind not in kinds | {"file"}:
            return ToolResult.error("attachment.unsupportedType")
    data = (await store.read(path, limit) if store is not None else
            await files_access.read_bytes(context, root, path, limit=limit, root_files=root_files))
    digest = hashlib.sha256(data).hexdigest()
    if attachment is not None and (attachment.sha256 != digest or attachment.size_bytes != len(data)):
        return ToolResult.error("attachment.storageInvalid")
    mime_type = (
        attachment.mime_type if attachment is not None
        else mimetypes.guess_type(path)[0] or "application/octet-stream"
    )
    if kinds == {"image"}:
        validated = await asyncio.to_thread(validate_image, data, image_mime_type(data) or "", max_bytes=limit)
        mime_type = validated.mime_type
    return MediaFile(
        path, data, mime_type, digest,
        TrustLevel(attachment.message.trust_level) if attachment is not None else context.model_trust_level,
        attachment,
    )

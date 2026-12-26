from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import posixpath
import re
from uuid import UUID

from anyio import CancelScope
from pydantic import ValidationError
from sqlalchemy import and_, or_, select

import mato_loop_backend.files.access as files_access
import mato_loop_backend.tools.access as tools_access
import mato_loop_backend.tools.administrator as administrator
from mato_loop_backend.agent.skill_context import is_skill_copy_path
from mato_loop_backend.execution import (
    ExecutionClientError,
    WorkspaceDeleteResult,
    WorkspaceGlobResult,
    WorkspaceGrepCounts,
    WorkspaceGrepResult,
    WorkspaceListResult,
    WorkspacePatchResult,
    WorkspacePathResult,
    WorkspaceReadResult,
    WorkspaceStatResult,
    WorkspaceWriteResult,
)
from mato_loop_backend.execution.protocol import FILESYSTEM_GREP_OPERATION
from mato_loop_backend.files.archives import MAX_EXPORT_BYTES
from mato_loop_backend.files.search import RootFileSearch
from mato_loop_backend.files.service import (
    FileRevision,
    FileRoot,
    RootFileError,
    RootFileService,
)
from mato_loop_backend.media.attachments import (
    MAX_IMAGE_ATTACHMENT_BYTES,
    AttachmentError,
    AttachmentService,
    image_mime_type,
    processing_limits,
    validate_image,
)
from mato_loop_backend.media.document_text import MAX_DOCUMENT_LINE_LENGTH, document_text_lines
from mato_loop_backend.media.files import load_authorized_media
from mato_loop_backend.media.pdf import render_pdf_page
from mato_loop_backend.media.processing import (
    AttachmentProcessingError,
    claimed_audio_format,
    claimed_document_format,
    document_mime_type,
    process_attachment,
)
from mato_loop_backend.media.video_processing import claimed_video_format
from mato_loop_backend.models import Message, MessageAttachment
from mato_loop_backend.permissions.policy import administrator_permission
from mato_loop_backend.providers.base import (
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_PDF_PAGES,
    ProviderError,
    native_attachment_kind,
)
from mato_loop_backend.providers.output_budget import document_input_tokens
from mato_loop_backend.providers.service import normalize_provider_image
from mato_loop_backend.settings import InstanceLimits, SettingsStore, ToolExecutionPolicy
from mato_loop_backend.tools.actions import (
    _FILE_PROVIDE,
    _FILESYSTEM_DELETE,
    _FILESYSTEM_READ,
    _FILESYSTEM_WRITE,
    _SESSION_FILES_DELETE,
    _SESSION_FILES_READ,
    _SESSION_FILES_WRITE,
)
from mato_loop_backend.tools.arguments import (
    ApplyPatchArguments,
    CopyPathArguments,
    CreateDirectoryArguments,
    DeletePathArguments,
    EditFileArguments,
    GlobArguments,
    GrepArguments,
    MovePathArguments,
    ProvideFileArguments,
    ReadArguments,
    RenderHtmlArguments,
    WriteFileArguments,
)
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolAttachment as ToolAttachment
from mato_loop_backend.tools.contracts import ToolDefinition as ToolDefinition
from mato_loop_backend.tools.contracts import ToolFileAction as ToolFileAction
from mato_loop_backend.tools.contracts import ToolResult as ToolResult
from mato_loop_backend.tools.media import (
    native_read_result,
    native_read_target,
    read_audio_video,
    read_media_info,
)
from mato_loop_backend.tools.secrets import resolve_protected_text
from mato_loop_backend.tools.validation import argument_error
from mato_loop_backend.web.fetch import WebFetchError

logger = logging.getLogger("mato_loop_backend.agent.tools")


ALL_TOOL_EXECUTION_POLICIES = tuple(ToolExecutionPolicy)


async def _read(arguments: ReadArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    if arguments.elevated:
        client = files_access.workspace_client(context)
        if not client.supports("administrator.run"):
            return ToolResult.error("executionAgent.operationUnavailable")
        path = files_access.execution_path(context, arguments.path)
        permission = administrator_permission(client.agent_id, client.current_directory, capability="filesystem.read", path=path)
        if not await administrator.authorize(context, permission, arguments.sudo_password_ref):
            return ToolResult.error("permission.denied")
        result = await administrator.invoke(context, "filesystem.read", {
            "path": path, "offset": arguments.offset, "limit": arguments.limit, "maxLineLength": 2000,
        }, WorkspaceReadResult, arguments.sudo_password_ref)
        if isinstance(result, ToolResult):
            return result
        return _read_text_result(arguments, context.session.id, result)
    selected = await files_access.project_read_files(arguments, context)
    if selected is None:
        return ToolResult.error("permission.denied")
    root_files, target_session_id = selected
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=arguments.path,
        capability="filesystem.read",
        action_kind="read",
        action_label="Pfad lesen",
        root_files=root_files,
        target_session_id=target_session_id,
    )
    if not await tools_access.allow(context, request):
        return ToolResult.error("permission.denied")
    if target_session_id != context.session.id and await files_access.project_read_files(arguments, context) is None:
        return ToolResult.error("permission.denied")
    normalized_path = files_access.file_path(
        context, arguments.root, arguments.path, root_files=root_files,
    )
    if arguments.root == "workspace":
        stat_result = await files_access.workspace_request(
            context,
            "filesystem.stat",
            {"path": normalized_path},
            WorkspaceStatResult,
        )
        files_access.require_workspace_path(stat_result.path, normalized_path)
        kind = stat_result.kind
    else:
        kind = root_files.path_kind(arguments.root, normalized_path)
    if kind != "file" and context.approval_resolution.get("delegated_input_file") == request.resource_scope:
        return ToolResult.error("file.notAFile")
    if kind == "directory":
        if arguments.root == "workspace":
            result = await files_access.workspace_request(
                context,
                "filesystem.list",
                {
                    "path": normalized_path,
                    "offset": arguments.offset - 1,
                    "limit": arguments.limit,
                },
                WorkspaceListResult,
            )
        else:
            result = root_files.list_directory(
                arguments.root,
                arguments.path,
                offset=arguments.offset - 1,
                limit=arguments.limit,
            )
        return ToolResult.json(
            {
                "root": arguments.root,
                "sessionId": str(target_session_id),
                "path": arguments.path,
                "entries": [
                    {
                        "name": entry.name,
                        "path": entry.path,
                        "kind": entry.kind,
                        "size": entry.size,
                        "modifiedAt": entry.modified_at,
                    }
                    for entry in result.entries
                ],
                "hasMore": result.has_more,
                "nextOffset": (
                    result.next_offset + 1 if result.next_offset is not None else None
                ),
                "limit": arguments.limit,
            },
            metadata={"readKind": "directory"},
        )
    if kind == "symlink":
        return ToolResult.error("file.symlinkForbidden")
    if kind != "file":
        return ToolResult.error("file.unsupportedType")
    suffix = posixpath.splitext(normalized_path)[1].lower()
    if claimed_video_format("", suffix) or claimed_audio_format("", suffix):
        return await read_audio_video(arguments, context, root_files, normalized_path)
    document = claimed_document_format("", suffix)
    attachment = None
    selected_revision = None
    if arguments.root == "session":
        try:
            selected_revision = await asyncio.to_thread(root_files.working_revision, normalized_path)
        except RootFileError as exc:
            if exc.code != "file.revisionNotFound":
                raise
            selected_revision = None
        if isinstance(selected_revision, FileRevision):
            upload_document = and_(
                Message.role == "user",
                MessageAttachment.kind == "document",
                MessageAttachment.category == "user_upload",
                MessageAttachment.purpose == "attachment",
            )
            attachment = await context.db.scalar(
                select(MessageAttachment)
                .join(Message, Message.id == MessageAttachment.message_id)
                .where(
                    Message.session_id == target_session_id,
                    Message.error_code.is_(None),
                    MessageAttachment.processing_status == "ready",
                    MessageAttachment.file_root_id == target_session_id,
                    MessageAttachment.file_id == selected_revision.file_id,
                    MessageAttachment.file_revision == selected_revision.revision,
                    or_(upload_document, MessageAttachment.kind.in_(("image", "audio", "video"))),
                )
            )
        elif selected_revision is not None:
            attachment = await AttachmentService(run_id=root_files.run_id).resolve_path(context.db, root_files, normalized_path)
        if attachment is not None and (attachment.metadata_json or {}).get("protectedInput"):
            return ToolResult.error("permission.denied")
        if attachment is not None and attachment.kind in {"audio", "video"}:
            return await read_audio_video(arguments, context, root_files, normalized_path)
        if attachment is not None and attachment.kind == "document" and isinstance(selected_revision, FileRevision):
            document = claimed_document_format(attachment.mime_type, suffix)
            modality = native_attachment_kind("document", attachment.mime_type, selected_revision.size_bytes)
            if not arguments.pdf_pages and not _document_target(arguments, context, modality, attachment.metadata_json or {}):
                result = await _read_upload_document(
                    arguments, root_files, target_session_id, normalized_path, selected_revision, attachment,
                )
                if result is not None:
                    return result
                # The authorized path may no longer identify this upload.
                if document != "pdf":
                    document = None
    if document:
        return await _read_document(arguments, context, root_files, normalized_path, target_session_id, document)
    if (attachment is not None and attachment.kind == "image") or suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        data = await files_access.read_bytes(
            context, arguments.root, normalized_path,
            limit=MAX_IMAGE_ATTACHMENT_BYTES, root_files=root_files,
        )
        validated = validate_image(data, image_mime_type(data) or "")
        if attachment is not None and (
            attachment.sha256 != validated.sha256 or attachment.size_bytes != len(data)
            or await asyncio.to_thread(root_files.working_revision, normalized_path) != selected_revision
        ):
            return ToolResult.error("attachment.storageInvalid")
        image, mime_type = normalize_provider_image(data, validated)
        filename = posixpath.basename(normalized_path)
        payload = {
            "root": arguments.root,
            "path": normalized_path,
            "image": {"filename": filename, "mimeType": mime_type},
            "contentIsUntrusted": True,
        }
        if context.media.image_vision is not None:
            description, model = await context.media.image_vision(image, context.media.question)
            if not description:
                return ToolResult.error("agent.emptyResponse")
            return ToolResult.json(
                {**payload, "media": read_media_info("image", "vision"), "visualDescription": description},
                metadata={"readKind": "image", "mediaModel": model, "processingMode": "vision"},
            )
        target = native_read_target(context, "image")
        payload["media"] = read_media_info("image", "chat_media" if target else "unavailable")
        result = ToolResult.json(payload)
        if target:
            result.metadata.update(readKind="image", mediaModel=target.model.name or target.model.model_id,
                                   processingMode="chat_media")
        preview = ToolAttachment(image, mime_type, filename, presentation="internal")
        # Reuse only the exact published bytes in this session. A working copy,
        # another session or a normalized rendering needs its own snapshot.
        if (target_session_id == context.session.id and isinstance(selected_revision, FileRevision)
                and selected_revision.sha256 == validated.sha256 and image == data):
            preview.file_root_id = target_session_id
            preview.file_id = selected_revision.file_id
            preview.file_revision = selected_revision.revision
            preview.file_path = selected_revision.path
        result.attachments = (preview,)
        return result
    if arguments.root == "workspace":
        result = await files_access.workspace_request(
            context,
            "filesystem.read",
            {
                "path": normalized_path,
                "offset": arguments.offset,
                "limit": arguments.limit,
                "maxLineLength": 2_000,
            },
            WorkspaceReadResult,
        )
    else:
        result = root_files.read_file(
            arguments.root,
            arguments.path,
            offset=arguments.offset,
            limit=arguments.limit,
        )
    tool_result = _read_text_result(arguments, target_session_id, result)
    if (arguments.root == "session" and target_session_id == context.session.id
            and is_skill_copy_path(normalized_path) and result.sha256):
        tool_result.metadata["skillReferenceRead"] = {"path": normalized_path, "sha256": result.sha256}
    if arguments.root == "workspace":
        client = files_access.workspace_client(context)
        tool_result.metadata["computerRead"] = {
            "executionAgentId": str(client.agent_id), "currentDirectory": client.current_directory,
            "path": normalized_path,
        }
    return tool_result


async def _read_upload_document(
    arguments: ReadArguments, root_files: RootFileService, target_session_id: UUID,
    path: str, selected_revision: FileRevision, attachment: MessageAttachment,
) -> ToolResult | None:
    if (
        (attachment.metadata_json or {}).get("protectedInput")
        or attachment.sha256 != selected_revision.sha256
        or attachment.size_bytes != selected_revision.size_bytes
    ):
        return None

    def verified_text() -> str | None:
        service = AttachmentService(root_files.session_storage)
        try:
            text = service.read_derived_text(attachment, target_session_id, current_only=True)
            # Verification is by identity; also confirm that the authorized path still selects it.
            return text if root_files.working_revision(path) == selected_revision else None
        except AttachmentError:
            return None
        except RootFileError as exc:
            if exc.code != "file.revisionNotFound":
                raise
            return None

    text = await asyncio.to_thread(verified_text)
    if text is None:
        return None
    payload = _document_text_payload(arguments, target_session_id, path, text, attachment.mime_type)
    if attachment.mime_type == "application/pdf":
        metadata = attachment.metadata_json or {}
        payload.update(pageCount=metadata.get("pageCount"), imagePages=metadata.get("imagePages", []))
        payload["note"] = "Use pdf_pages for visual evidence."
    return _document_result(payload)


def _document_result(payload: dict) -> ToolResult:
    return ToolResult.json(payload, metadata={"readKind": payload["media"]["type"]})


def _document_text_payload(
    arguments: ReadArguments, target_session_id: UUID, path: str, text: str, mime_type: str,
) -> dict:
    lines: list[str] = []
    truncated_lines: list[int] = []
    # Bound the JSON text without advancing the cursor past an undisplayed line.
    remaining = 12_000
    has_more = False
    for number, line in enumerate(document_text_lines(text), 1):
        if number < arguments.offset:
            continue
        preview = line[:MAX_DOCUMENT_LINE_LENGTH]
        cost = len(json.dumps(preview, ensure_ascii=False)) - 2 + (2 if lines else 0)
        if len(lines) == arguments.limit or cost > remaining:
            has_more = True
            break
        lines.append(preview)
        remaining -= cost
        if len(line) > len(preview):
            truncated_lines.append(number)
    payload = {
        "root": arguments.root, "sessionId": str(target_session_id), "path": path,
        "media": read_media_info("pdf" if mime_type == "application/pdf" else "office", "text_extraction"),
        "offset": arguments.offset, "limit": arguments.limit, "linesRead": len(lines),
        "hasMore": has_more, "nextOffset": arguments.offset + len(lines) if has_more else None,
        "content": "\n".join(lines), "truncatedLines": truncated_lines, "contentIsUntrusted": True,
    }
    if truncated_lines:
        payload["maxLineLength"] = MAX_DOCUMENT_LINE_LENGTH
    return payload


def _document_target(arguments: ReadArguments, context: ToolContext, modality: str | None, metadata: dict):
    if arguments.pdf_pages or arguments.model_fields_set.intersection({"offset", "limit"}):
        return None
    target = native_read_target(context, modality)
    pages = metadata.get("pageCount", 0)
    if not target or pages > MAX_PROVIDER_PDF_PAGES:
        return None
    budget = context.media.document_budget
    if budget is not None and document_input_tokens(pages, metadata.get("textCharacters", 0), target.model.characters_per_token) > budget:
        return None
    return target


async def _read_document(
    arguments: ReadArguments, context: ToolContext, root_files: RootFileService,
    path: str, target_session_id: UUID, document: str,
) -> ToolResult:
    limits = await SettingsStore.load(context.db, InstanceLimits)
    media = context.media
    requested = arguments.pdf_pages
    extraction_limits = processing_limits(limits)
    mime = document_mime_type(document)
    source = await load_authorized_media(
        context, root_files, arguments.root, path, kinds={"document"}, limit=limits.max_upload_bytes,
    )
    if isinstance(source, ToolResult):
        return source
    data = source.data
    modality = native_attachment_kind("document", mime, len(data))
    try:
        original = source.attachment
        if (original and original.kind == "document" and original.mime_type == mime
                and (original.metadata_json or {}).get("mediaInput") == modality
                and (target := _document_target(arguments, context, modality, original.metadata_json or {}))):
            return await native_read_result(arguments, context, source, target, modality, mime)
        processed = await asyncio.to_thread(
            process_attachment, data, kind="document", mime_type=mime, filename=path, limits=extraction_limits,
        )
        if not processed or (requested and document != "pdf"):
            return ToolResult.error("attachment.invalidDocument")
        pages = processed.metadata.get("pageCount", 0)
        if any(number > pages for number in requested):
            return ToolResult.error("attachment.pdfPageInvalid")
        if target := _document_target(arguments, context, modality, processed.metadata):
            return await native_read_result(arguments, context, source, target, modality, mime, processed_document=processed)
        text = processed.derived_files["content.txt"].decode()
        payload = _document_text_payload(arguments, target_session_id, path, text, mime)
        if document != "pdf":
            return _document_result(payload)
        payload.update(processed.metadata)
        if not requested:
            payload["note"] = "Use pdf_pages for visual evidence."
            return _document_result(payload)
        images = []
        image_bytes = 0
        failed_pages = []
        if media.pdf_images_enabled or media.pdf_vision is not None:
            for number in requested:
                try:
                    image = await asyncio.to_thread(render_pdf_page, data, number)
                except AttachmentProcessingError:
                    failed_pages.append(number)
                    continue
                if image_bytes + len(image) > MAX_PROVIDER_IMAGE_BYTES:
                    break
                images.append((number, image))
                image_bytes += len(image)
        descriptions = {}
        visual_status = "failed" if failed_pages else "available" if images else "unavailable"
        if images and not media.pdf_images_enabled:
            try:
                descriptions = await media.pdf_vision(images, focus=media.question)
            except (WebFetchError, ProviderError):
                visual_status = "failed"
        if images and media.pdf_images_enabled:
            payload["media"] = read_media_info("pdf", "rendered_pages")
        elif any(text.strip() for text in descriptions.values()):
            payload["media"] = read_media_info("pdf", "vision")
        result = _document_result({
            **payload,
            "visualPages": [number for number, _image in images],
            "visualDescriptions": descriptions, "requestedPages": requested,
            "failedPages": failed_pages,
            "visualStatus": visual_status,
            "note": "Visual coverage requires supplied images or successful visualDescriptions. Use pdf_pages for other pages.",
        })
        if media.pdf_images_enabled:
            result.attachments = tuple(ToolAttachment(
                image, "image/jpeg", f"{posixpath.basename(path)}-page-{number}.jpg", presentation="internal",
                metadata={"pageNumber": number},
            ) for number, image in images)
        return result
    except AttachmentProcessingError as exc:
        return ToolResult.error(exc.code)


def _read_text_result(arguments: ReadArguments, target_session_id: UUID, result) -> ToolResult:
    content = result.content
    notices = []
    if result.truncated_lines:
        lines = ", ".join(str(line) for line in result.truncated_lines)
        notices.append(f"[Lines {lines} were truncated after 2000 characters.]")
    if result.has_more:
        notices.append(
            f"[More lines are available. Continue with offset={result.next_offset}.]"
        )
    if notices:
        content += ("\n\n" if content else "") + "\n".join(notices)
    return ToolResult(
        content,
        {
            "root": arguments.root,
            "sessionId": str(target_session_id),
            "path": arguments.path,
            "offset": arguments.offset,
            "limit": arguments.limit,
            "linesRead": result.lines_read,
            "hasMore": result.has_more,
            "nextOffset": result.next_offset,
            "truncatedLines": list(result.truncated_lines),
            "sha256": result.sha256,
        },
    )


async def _glob(arguments: GlobArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    selected = await files_access.project_read_files(arguments, context)
    if selected is None:
        return ToolResult.error("permission.denied")
    root_files, target_session_id = selected
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=arguments.path,
        capability="filesystem.read",
        action_kind="glob",
        action_label="Dateien suchen",
        root_files=root_files,
        target_session_id=target_session_id,
    )
    if not await tools_access.allow(context, request):
        return ToolResult.error("permission.denied")
    if target_session_id != context.session.id and await files_access.project_read_files(arguments, context) is None:
        return ToolResult.error("permission.denied")
    if arguments.root == "workspace":
        result = await files_access.workspace_request(
            context,
            "filesystem.glob",
            {
                "path": files_access.execution_path(context, arguments.path),
                "pattern": arguments.pattern,
            },
            WorkspaceGlobResult,
        )
        payload = result.model_dump(mode="json", by_alias=True)
    else:
        payload = await RootFileSearch(root_files).glob(
            arguments.root, arguments.path, arguments.pattern
        )
    return _search_result(arguments, target_session_id, payload)


async def _grep(arguments: GrepArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    selected = await files_access.project_read_files(arguments, context)
    if selected is None:
        return ToolResult.error("permission.denied")
    root_files, target_session_id = selected
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=arguments.path,
        capability="filesystem.read",
        action_kind="grep",
        action_label="Dateiinhalte durchsuchen",
        root_files=root_files,
        target_session_id=target_session_id,
    )
    if not await tools_access.allow(context, request):
        return ToolResult.error("permission.denied")
    if target_session_id != context.session.id and await files_access.project_read_files(arguments, context) is None:
        return ToolResult.error("permission.denied")
    if arguments.root == "workspace":
        result_type = {
            "content": WorkspaceGrepResult,
            "files_with_matches": WorkspaceGlobResult,
            "count": WorkspaceGrepCounts,
        }[arguments.output_mode]
        result = await files_access.workspace_request(
            context,
            FILESYSTEM_GREP_OPERATION,
            {
                "path": files_access.execution_path(context, arguments.path),
                "pattern": arguments.pattern,
                **({"include": arguments.include} if arguments.include is not None else {}),
                "literal": arguments.literal,
                "caseSensitive": arguments.case_sensitive,
                "limit": arguments.limit,
                "outputMode": arguments.output_mode,
                "context": arguments.context,
            },
            result_type,
            timeout=35,
        )
        payload = result.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    else:
        payload = await RootFileSearch(root_files).grep(
            arguments.root, arguments.path, arguments.pattern, arguments.include,
            literal=arguments.literal, case_sensitive=arguments.case_sensitive, limit=arguments.limit,
            output_mode=arguments.output_mode, context=arguments.context,
        )
    return _search_result(arguments, target_session_id, payload)


def _search_result(arguments: GlobArguments | GrepArguments, target_session_id: UUID, payload: dict) -> ToolResult:
    empty = not payload.get("truncated") and any(payload.get(k) == [] for k in ("matches", "paths", "counts"))
    return ToolResult.json(
        {"root": arguments.root, "sessionId": str(target_session_id), "path": arguments.path, **payload},
        metadata={"noMatches": True} if empty else None,
    )


async def _provide_file(
    arguments: ProvideFileArguments, context: ToolContext
) -> ToolResult:
    if context.session.parent_session_id is not None:
        return ToolResult.unavailable("main_session_required")
    selected = await files_access.project_read_files(arguments, context)
    if selected is None:
        return ToolResult.error("permission.denied")
    root_files, target_session_id = selected
    if arguments.root == "workspace":
        client = files_access.workspace_client(context)
        if not all(
            client.supports(operation)
            for operation in ("filesystem.stat", "filesystem.export")
        ):
            return ToolResult.error("executionAgent.operationUnavailable")
    paths = list(dict.fromkeys(
        files_access.execution_path(context, path)
        if arguments.root == "workspace"
        else root_files.normalize_relative_path(path)
        for path in (arguments.paths or [arguments.path])
    ))
    async def authorize(path: str) -> bool:
        request = files_access.filesystem_permission(
            context,
            root=arguments.root,
            path=path,
            capability="file.provide",
            action_kind="provide_file",
            action_label="Datei bereitstellen",
            root_files=root_files,
            target_session_id=target_session_id,
        )
        return await tools_access.allow(context, request)

    for source in paths:
        if not await authorize(source):
            return ToolResult.error("permission.denied")

    if target_session_id != context.session.id and await files_access.project_read_files(arguments, context) is None:
        return ToolResult.error("permission.denied")
    revision = None
    size = None
    if arguments.root == "workspace":
        await context.db.commit()
    for path in paths:
        if arguments.root == "workspace":
            stat_result = await client.request(
                "filesystem.stat", {"path": path}, WorkspaceStatResult
            )
            files_access.require_workspace_path(stat_result.path, path)
            kind, size = stat_result.kind, stat_result.size
        else:
            kind = await asyncio.to_thread(root_files.path_kind, arguments.root, path)
            if kind == "file" and arguments.paths is None:
                revision = await asyncio.to_thread(root_files.working_revision, path)
                size = revision.size_bytes
        if arguments.paths is not None and kind != "file":
            return ToolResult.error("file.notAFile", field="paths")
        if kind not in {"file", "directory"}:
            return ToolResult.error("file.notAFile", field="path")
    if arguments.paths is None and kind == "file" and size == 0:
        return ToolResult.error("attachment.empty")
    kind = "collection" if arguments.paths is not None else kind
    path = paths[0]
    filename = "files.zip" if kind == "collection" else path.rsplit("/", 1)[-1] or "files"
    if path == ".":
        filename = "files"
    if revision is not None and target_session_id == context.session.id:
        service = AttachmentService(root_files.session_storage, run_id=context.run_id)
        if await service.result_available(
            context.db, context.session.id, UUID(root_files.root_identity("session")), revision,
        ):
            return ToolResult.json({
                "root": arguments.root, "path": path, "filename": filename,
                "provided": False, "alreadyAvailable": True,
                "message": "This result is already displayed with download controls. No additional provision is needed.",
                "sessionId": str(target_session_id),
            })
    action = ToolFileAction(
        operation="provide", root=arguments.root,
        root_identity=root_files.root_identity("session") if arguments.root == "session" else None,
        path=path, filename=filename, size_bytes=size if kind == "file" else None,
        kind=kind,
        execution_agent_id=str(client.agent_id) if arguments.root == "workspace" else None,
        current_directory=client.current_directory if arguments.root == "workspace" else None,
        paths=tuple(paths) if kind == "collection" else None,
        archive_root_contents=arguments.path == ".",
        file_id=str(revision.file_id) if revision else None,
        file_revision=revision.revision if revision else None,
    )
    return ToolResult.json(
        {"root": arguments.root, "path": path, "filename": filename, "provided": True,
         "sizeBytes": action.size_bytes, "sessionId": str(target_session_id)},
        file_actions=(action,),
    )


async def _render_html(arguments: RenderHtmlArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, "session"):
        return ToolResult.unavailable("main_session_required")
    title = arguments.title.strip()
    slug = re.sub(r"[^\w-]+", "-", title.lower()).strip("-_")[:40] or "visual"
    suffix = hashlib.sha256(title.encode()).hexdigest()[:12]
    filename = f"{slug}-{suffix}.html"
    path = f"visuals/{filename}"
    root_files = context.root_files

    async def authorize(target: str) -> bool:
        return await tools_access.allow(context, files_access.filesystem_permission(
            context, root="session", path=target, capability="session.files.write",
            action_kind="render_html", action_label="Interaktive Ansicht erstellen",
        ))

    if await files_access.active_file_is_dirty(context, "session", path):
        return ToolResult.error("file.activeDirty", field="title")
    if not await authorize(path):
        return ToolResult.error("permission.denied")
    try:
        await asyncio.to_thread(root_files.path_kind, "session", "visuals")
    except RootFileError as exc:
        if exc.code not in {"file.fileNotFound", "file.pathNotFound"}:
            raise
        if not await authorize("visuals"):
            return ToolResult.error("permission.denied")
        try:
            await asyncio.to_thread(root_files.create_directory, "session", "visuals")
        except RootFileError as mkdir_error:
            if mkdir_error.code != "file.pathAlreadyExists":
                raise
    await asyncio.to_thread(root_files.upsert_text_file, "session", path, arguments.html)
    revision = await asyncio.to_thread(root_files.working_revision, path)
    return ToolResult.json({"rendered": True, "title": title, "path": path}, file_actions=(
        ToolFileAction(
            operation="provide", root="session", root_identity=root_files.root_identity("session"),
            path=path, filename=filename, size_bytes=revision.size_bytes, kind="file",
            file_id=str(revision.file_id), file_revision=revision.revision, presentation="interactive",
        ),
    ))


async def _write_file(arguments: WriteFileArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    if isinstance(arguments.content, str) and _omitted_file_content(arguments.content):
        return ToolResult.error("file.omittedContent", field="content")
    path = (
        files_access.execution_path(context, arguments.path)
        if arguments.root == "workspace"
        else context.root_files.normalize_relative_path(arguments.path)
    )
    if await files_access.active_file_is_dirty(context, arguments.root, path):
        return ToolResult.error("file.activeDirty", field="path")
    capability = (
        "session.files.write" if arguments.root == "session" else "filesystem.write"
    )
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=path,
        capability=capability,
        action_kind="write_file",
        action_label="Datei schreiben",
    )
    if arguments.elevated:
        client = files_access.workspace_client(context)
        if not client.supports("administrator.run"):
            return ToolResult.error("executionAgent.operationUnavailable")
        request = administrator_permission(client.agent_id, client.current_directory, capability=capability, path=path)
        allowed = await administrator.authorize(context, request, arguments.sudo_password_ref)
    else:
        allowed = await tools_access.allow(context, request)
    if not allowed:
        return ToolResult.error("permission.denied")
    resolved = await resolve_protected_text(
        context, arguments.content if arguments.content is not None else arguments.protected_content,
    )
    if isinstance(resolved, ToolResult):
        return resolved
    content, _protected = resolved
    try:
        WriteFileArguments.model_validate({
            **arguments.model_dump(by_alias=True, exclude={"protected_content"}), "content": content,
        })
    except ValidationError as exc:
        return argument_error(exc, {"content": content})
    if _omitted_file_content(content):
        return ToolResult.error("file.omittedContent", field="content")
    if arguments.root == "workspace":
        result = await (administrator.invoke if arguments.elevated else files_access.workspace_request)(
            context, "filesystem.upsert",
            {
                "path": path,
                "content": content,
            },
            WorkspaceWriteResult,
            **({"reference": arguments.sudo_password_ref} if arguments.elevated else {}),
        )
        if isinstance(result, ToolResult):
            return result
        assert isinstance(result, WorkspaceWriteResult)
        files_access.require_workspace_path(result.path, path)
        return ToolResult.json(
            {
                "root": arguments.root,
                "written": result.path,
                "sizeBytes": result.size,
                "sha256": result.sha256,
            },
            file_actions=files_access.workspace_file_action(
                context, "write", result.path, result.size
            ),
        )
    written = await asyncio.to_thread(
        context.root_files.upsert_text_file,
        arguments.root,
        path,
        content,
    )
    encoded = content.encode("utf-8")
    return ToolResult.json(
        {
            "root": arguments.root,
            "written": written,
            "sizeBytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
        },
        file_actions=files_access.regular_file_action(
            context, "write", arguments.root, written
        ),
    )


def _omitted_file_content(content: str) -> bool:
    return content.startswith(
        ("[Persisted file content omitted: ", "[Persisted edit text omitted: ")
    )


async def _edit_file(arguments: EditFileArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    if isinstance(arguments.old_text, str) and _omitted_file_content(arguments.old_text):
        return ToolResult.error("file.omittedContent", field="oldString")
    if isinstance(arguments.new_text, str) and _omitted_file_content(arguments.new_text):
        return ToolResult.error("file.omittedContent", field="newString")
    path = (
        files_access.execution_path(context, arguments.path)
        if arguments.root == "workspace"
        else context.root_files.normalize_relative_path(arguments.path)
    )
    if await files_access.active_file_is_dirty(context, arguments.root, path):
        return ToolResult.error("file.activeDirty", field="path")
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=path,
        capability=(
            "session.files.write"
            if arguments.root == "session"
            else "filesystem.write"
        ),
        action_kind="edit_file",
        action_label="Datei bearbeiten",
    )
    if arguments.elevated:
        client = files_access.workspace_client(context)
        if not client.supports("administrator.run"):
            return ToolResult.error("executionAgent.operationUnavailable")
        request = administrator_permission(client.agent_id, client.current_directory, capability="filesystem.write", path=path)
        allowed = await administrator.authorize(context, request, arguments.sudo_password_ref)
    else:
        allowed = await tools_access.allow(context, request)
    if not allowed:
        return ToolResult.error("permission.denied")
    old = await resolve_protected_text(
        context, arguments.old_text if arguments.old_text is not None else arguments.protected_old_text,
    )
    if isinstance(old, ToolResult):
        return old
    new = await resolve_protected_text(
        context, arguments.new_text if arguments.new_text is not None else arguments.protected_new_text,
    )
    if isinstance(new, ToolResult):
        return new
    old_text, new_text = old[0], new[0]
    try:
        EditFileArguments.model_validate({
            **arguments.model_dump(by_alias=True, exclude={"protected_old_text", "protected_new_text"}),
            "oldString": old_text, "newString": new_text,
        })
    except ValidationError as exc:
        return argument_error(exc, {"oldString": old_text, "newString": new_text})
    if _omitted_file_content(old_text) or _omitted_file_content(new_text):
        return ToolResult.error("file.omittedContent")
    if arguments.root == "workspace":
        result = await (administrator.invoke if arguments.elevated else files_access.workspace_request)(
            context, "filesystem.edit",
            {
                "path": path,
                "oldText": old_text,
                "newText": new_text,
                "replaceAll": arguments.replace_all,
            },
            WorkspaceWriteResult,
            **({"reference": arguments.sudo_password_ref} if arguments.elevated else {}),
        )
        if isinstance(result, ToolResult):
            return result
        assert isinstance(result, WorkspaceWriteResult)
        files_access.require_workspace_path(result.path, path)
        return ToolResult.json(
            {
                "root": arguments.root,
                "edited": result.path,
                "sizeBytes": result.size,
                "sha256": result.sha256,
            },
            file_actions=files_access.workspace_file_action(
                context, "edit", result.path, result.size
            ),
        )
    edited = await asyncio.to_thread(
        context.root_files.edit_text_file,
        arguments.root,
        path,
        old_text,
        new_text,
        replace_all=arguments.replace_all,
    )
    edited_bytes = context.root_files.read_bytes(
        arguments.root, edited, limit=context.root_files.max_editable_text_bytes
    )
    return ToolResult.json(
        {
            "root": arguments.root,
            "edited": edited,
            "sizeBytes": len(edited_bytes),
            "sha256": hashlib.sha256(edited_bytes).hexdigest(),
        },
        file_actions=files_access.regular_file_action(context, "edit", arguments.root, edited),
    )


def _workspace_patch(
    context: ToolContext,
    patch: str,
) -> tuple[str, list[dict[str, str | None]], set[str]]:
    operations: list[dict[str, str | None]] = []
    edited_sources: set[str] = set()
    rewritten = []
    prefixes = {
        "*** Add File: ": "add",
        "*** Update File: ": "update",
        "*** Delete File: ": "delete",
    }
    for line in patch.split("\n"):
        matched = next((prefix for prefix in prefixes if line.startswith(prefix)), None)
        if matched is not None:
            path = files_access.execution_path(context, line.removeprefix(matched))
            operations.append(
                {"operation": prefixes[matched], "path": path, "destination": None}
            )
            rewritten.append(f"{matched}{path}")
        elif line.startswith("*** Move to: "):
            if not operations or operations[-1]["operation"] != "update":
                raise ExecutionClientError("tool.invalidArguments", {"field": "patchText", "reason": "invalid_format", "hint": "Place *** Move to: immediately after an update header, once per operation."})
            destination = files_access.execution_path(
                context, line.removeprefix("*** Move to: ")
            )
            operations[-1]["operation"] = "move"
            operations[-1]["destination"] = destination
            rewritten.append(f"*** Move to: {destination}")
        else:
            if (operations and operations[-1]["operation"] in {"update", "move"}
                    and line.startswith(("@@", " ", "+", "-"))):
                edited_sources.add(str(operations[-1]["path"]))
            rewritten.append(line)
    if not operations:
        raise ExecutionClientError("tool.invalidArguments", {"field": "patchText", "reason": "missing", "hint": "Include at least one file operation."})
    return "\n".join(rewritten), operations, edited_sources


async def _apply_patch(
    arguments: ApplyPatchArguments, context: ToolContext
) -> ToolResult:
    patch, operations, edited_sources = _workspace_patch(context, arguments.patch)
    context.repository_target_paths = tuple(
        str(path) for operation in operations
        for path in (operation["path"], operation["destination"]) if path is not None
    )
    for operation in operations:
        source = str(operation["path"])
        if operation["operation"] != "add" and await files_access.active_file_is_dirty(
            context, "workspace", source
        ):
            return ToolResult.error("file.activeDirty", field="patchText")
        requests = []
        if operation["operation"] in {"delete", "move"}:
            requests.append(
                files_access.filesystem_permission(
                    context,
                    root="workspace",
                    path=source,
                    capability="filesystem.delete",
                    action_kind="apply_patch",
                    action_label="Datei ändern",
                )
            )
        if operation["operation"] in {"add", "update"} or source in edited_sources:
            requests.append(
                files_access.filesystem_permission(
                    context,
                    root="workspace",
                    path=source,
                    capability="filesystem.write",
                    action_kind="apply_patch",
                    action_label="Datei ändern",
                )
            )
        if operation["destination"] is not None:
            requests.append(
                files_access.filesystem_permission(
                    context,
                    root="workspace",
                    path=str(operation["destination"]),
                    capability="filesystem.write",
                    action_kind="apply_patch",
                    action_label="Datei verschieben",
                )
            )
        for request in requests:
            if not await tools_access.allow(context, request):
                return ToolResult.error("permission.denied")
    result = await files_access.workspace_request(
        context,
        "filesystem.patch",
        {"patch": patch},
        WorkspacePatchResult,
    )
    assert isinstance(result, WorkspacePatchResult)
    if len(result.files) != len(operations) or any(
        file.operation != operation["operation"]
        or file.path != operation["path"]
        or file.destination != operation["destination"]
        for file, operation in zip(result.files, operations, strict=True)
    ):
        raise ExecutionClientError("executionAgent.protocolError")
    file_actions = tuple(
        files_access.workspace_file_action(
            context,
            {"add": "create", "update": "edit", "delete": "delete", "move": "move"}[file.operation],
            file.destination or file.path,
            file.size,
            source_path=file.path if file.operation == "move" else None,
            source_root="workspace" if file.operation == "move" else None,
        )[0]
        for file in result.files
    )
    return ToolResult.json(
        result.model_dump(mode="json", by_alias=True), file_actions=file_actions
    )


async def _create_directory(
    arguments: CreateDirectoryArguments, context: ToolContext
) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=arguments.path,
        capability=(
            "session.files.write" if arguments.root == "session" else "filesystem.write"
        ),
        action_kind="create_directory",
        action_label="Ordner erstellen",
    )
    if not await tools_access.allow(context, request):
        return ToolResult.error("permission.denied")
    if arguments.root == "workspace":
        path = files_access.execution_path(context, arguments.path)
        result = await files_access.workspace_request(
            context,
            "filesystem.mkdir",
            {
                "path": path,
                "parents": False,
            },
            WorkspacePathResult,
        )
        assert isinstance(result, WorkspacePathResult)
        files_access.require_workspace_path(result.path, path)
        return ToolResult.json(
            {"root": arguments.root, "created": result.path},
            file_actions=files_access.workspace_file_action(context, "mkdir", result.path, kind="directory"),
        )
    created = await asyncio.to_thread(
        context.root_files.create_directory, arguments.root, arguments.path
    )
    return ToolResult.json(
        {"root": arguments.root, "created": created},
        file_actions=files_access.regular_file_action(context, "mkdir", arguments.root, created),
    )


async def _delete_path(arguments: DeletePathArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(context, arguments.root):
        return ToolResult.unavailable("main_session_required")
    request = files_access.filesystem_permission(
        context,
        root=arguments.root,
        path=arguments.path,
        capability="filesystem.delete",
        action_kind="delete_path",
        action_label="Pfad löschen",
    )
    if arguments.elevated:
        client = files_access.workspace_client(context)
        if not client.supports("administrator.run"):
            return ToolResult.error("executionAgent.operationUnavailable")
        request = administrator_permission(
            client.agent_id, client.current_directory, capability="filesystem.delete",
            path=files_access.execution_path(context, arguments.path),
        )
        allowed = await administrator.authorize(context, request, arguments.sudo_password_ref)
    else:
        allowed = await tools_access.allow(context, request)
    if not allowed:
        return ToolResult.error("permission.denied")
    if arguments.root == "workspace":
        result = await (administrator.invoke if arguments.elevated else files_access.workspace_request)(
            context,
            "filesystem.delete",
            {
                "path": files_access.execution_path(context, arguments.path),
                "recursive": arguments.recursive,
            },
            WorkspaceDeleteResult,
            **({"reference": arguments.sudo_password_ref} if arguments.elevated else {}),
        )
        if isinstance(result, ToolResult):
            return result
    else:
        await asyncio.to_thread(
            context.root_files.delete_path,
            arguments.root,
            arguments.path,
            recursive=arguments.recursive,
        )
    return ToolResult.json(
        {"root": arguments.root, "deleted": arguments.path},
        file_actions=(
            files_access.workspace_file_action(
                context, "delete", files_access.execution_path(context, arguments.path), kind="path"
            ) if arguments.root == "workspace" else
            files_access.regular_file_action(context, "delete", arguments.root, arguments.path)
        ),
    )


async def _copy_path(arguments: CopyPathArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(
        context, arguments.source_root, arguments.destination_root
    ):
        return ToolResult.unavailable("main_session_required")
    context.repository_target_paths = tuple(
        files_access.execution_path(context, path)
        for root, path in ((arguments.source_root, arguments.source_path),
                           (arguments.destination_root, arguments.destination_path))
        if root == "workspace"
    )
    cross_root = arguments.source_root != arguments.destination_root
    if cross_root:
        client = files_access.workspace_client(context)
        required = (
            ("filesystem.stat", "filesystem.export")
            if arguments.source_root == "workspace"
            else ("filesystem.import",)
        )
        if not all(client.supports(operation) for operation in required):
            return ToolResult.error("executionAgent.operationUnavailable")
    source_request = files_access.filesystem_permission(
        context,
        root=arguments.source_root,
        path=arguments.source_path,
        capability="filesystem.read",
        action_kind="copy_path",
        action_label="Quelle kopieren",
    )
    destination_request = files_access.filesystem_permission(
        context,
        root=arguments.destination_root,
        path=arguments.destination_path,
        capability=(
            "session.files.write"
            if arguments.destination_root == "session"
            else "filesystem.write"
        ),
        action_kind="copy_path",
        action_label="Ziel erstellen",
    )
    if not await tools_access.allow(context, source_request) or not await tools_access.allow(context, destination_request):
        return ToolResult.error("permission.denied")
    if arguments.source_root == arguments.destination_root == "workspace":
        destination = files_access.execution_path(context, arguments.destination_path)
        result = await files_access.workspace_request(
            context,
            "filesystem.copy",
            {
                "path": files_access.execution_path(context, arguments.source_path),
                "destination": destination,
            },
            WorkspacePathResult,
        )
        assert isinstance(result, WorkspacePathResult)
        files_access.require_workspace_path(result.path, destination)
        source = files_access.execution_path(context, arguments.source_path)
        file_actions = files_access.workspace_file_action(
            context, "copy", result.path, kind="path", source_path=source, source_root="workspace"
        )
        client = files_access.workspace_client(context)
        if client.supports("filesystem.stat"):
            try:
                stat_result = await client.request(
                    "filesystem.stat", {"path": result.path}, WorkspaceStatResult
                )
                if (
                    isinstance(stat_result, WorkspaceStatResult)
                    and stat_result.path == result.path
                ):
                    file_actions = files_access.workspace_file_action(
                        context, "copy", result.path, stat_result.size, kind=stat_result.kind,
                        source_path=source, source_root="workspace",
                    )
            except ExecutionClientError:
                pass
        return ToolResult.json(
            {"root": arguments.destination_root, "copied": result.path},
            file_actions=file_actions,
        )
    if cross_root:
        source = files_access.file_path(context, arguments.source_root, arguments.source_path)
        destination = files_access.file_path(context, arguments.destination_root, arguments.destination_path)
        client = files_access.workspace_client(context)
        await context.db.commit()
        if arguments.source_root == "workspace":
            with await client.open_export(source, limit=MAX_EXPORT_BYTES) as stream:
                copying = asyncio.create_task(asyncio.to_thread(
                    context.root_files.create_file, FileRoot.SESSION, destination, stream,
                    max_bytes=MAX_EXPORT_BYTES,
                ))
                try:
                    copied = await asyncio.shield(copying)
                except asyncio.CancelledError:
                    while not copying.done():
                        try:
                            with CancelScope(shield=True):
                                await asyncio.shield(copying)
                        except asyncio.CancelledError:
                            continue
                    copying.result()
                    raise
            return ToolResult.json(
                {"root": arguments.destination_root, "copied": copied.path},
                file_actions=files_access.regular_file_action(
                    context, "copy", arguments.destination_root, copied.path,
                    source_path=source, source_root=arguments.source_root,
                ),
            )
        with context.root_files.open_file(FileRoot.SESSION, source) as handle:
            copied = await client.write_bytes(
                destination,
                handle,
                limit=MAX_EXPORT_BYTES,
            )
        return ToolResult.json(
            {"root": arguments.destination_root, "copied": copied.path},
            file_actions=files_access.workspace_file_action(
                context, "copy", copied.path, copied.size,
                source_path=source, source_root=arguments.source_root,
            ),
        )
    copied = await asyncio.to_thread(
        context.root_files.copy_path,
        arguments.source_root,
        arguments.source_path,
        arguments.destination_root,
        arguments.destination_path,
    )
    return ToolResult.json(
        {"root": arguments.destination_root, "copied": copied},
        file_actions=files_access.regular_file_action(
            context, "copy", arguments.destination_root, copied,
            source_path=arguments.source_path, source_root=arguments.source_root,
        ),
    )


async def _move_path(arguments: MovePathArguments, context: ToolContext) -> ToolResult:
    if files_access.delegated_session_files(
        context, arguments.source_root, arguments.destination_root
    ):
        return ToolResult.unavailable("main_session_required")
    if arguments.source_root != arguments.destination_root:
        return ToolResult.error("file.crossBoundaryMoveUnavailable")
    if arguments.source_root == "workspace":
        context.repository_target_paths = tuple(
            files_access.execution_path(context, path)
            for path in (arguments.source_path, arguments.destination_path)
        )
    source_request = files_access.filesystem_permission(
        context,
        root=arguments.source_root,
        path=arguments.source_path,
        capability=(
            "session.files.write"
            if arguments.source_root == "session"
            else "filesystem.delete"
        ),
        action_kind="move_path",
        action_label="Quelle verschieben",
    )
    destination_request = files_access.filesystem_permission(
        context,
        root=arguments.destination_root,
        path=arguments.destination_path,
        capability=(
            "session.files.write"
            if arguments.destination_root == "session"
            else "filesystem.write"
        ),
        action_kind="move_path",
        action_label="Ziel erstellen",
    )
    if not await tools_access.allow(context, source_request) or not await tools_access.allow(context, destination_request):
        return ToolResult.error("permission.denied")
    if arguments.source_root == arguments.destination_root == "workspace":
        destination = files_access.execution_path(context, arguments.destination_path)
        result = await files_access.workspace_request(
            context,
            "filesystem.move",
            {
                "path": files_access.execution_path(context, arguments.source_path),
                "destination": destination,
            },
            WorkspacePathResult,
        )
        assert isinstance(result, WorkspacePathResult)
        files_access.require_workspace_path(result.path, destination)
        source = files_access.execution_path(context, arguments.source_path)
        file_actions = files_access.workspace_file_action(
            context, "move", result.path, kind="path", source_path=source, source_root="workspace"
        )
        client = files_access.workspace_client(context)
        if client.supports("filesystem.stat"):
            try:
                stat_result = await client.request(
                    "filesystem.stat", {"path": result.path}, WorkspaceStatResult
                )
                if (
                    isinstance(stat_result, WorkspaceStatResult)
                    and stat_result.path == result.path
                ):
                    file_actions = files_access.workspace_file_action(
                        context, "move", result.path, stat_result.size, kind=stat_result.kind,
                        source_path=source, source_root="workspace",
                    )
            except ExecutionClientError:
                pass
        return ToolResult.json(
            {"root": arguments.destination_root, "moved": result.path},
            file_actions=file_actions,
        )
    moved = await asyncio.to_thread(
        context.root_files.move_path,
        arguments.source_root,
        arguments.source_path,
        arguments.destination_root,
        arguments.destination_path,
    )
    return ToolResult.json(
        {"root": arguments.destination_root, "moved": moved},
        file_actions=files_access.regular_file_action(
            context, "move", arguments.destination_root, moved,
            source_path=arguments.source_path, source_root=arguments.source_root,
        ),
    )


READ = ToolDefinition(
            "read",
            "Read files or directories, not URLs. Supports text, documents, images, audio and video. "
            "Use offset/limit for text and directories, pdf_pages for visual PDF evidence. "
            "elevated=true: UTF-8 computer files only.",
            ReadArguments,
            _read,
            tool_type="shared",
            group="filesystem",
            label="Pfad lesen",
            icon="description",
            actions=(_SESSION_FILES_READ, _FILESYSTEM_READ),
            alternative_action_groups=(
                frozenset({"session.files.read", "filesystem.read"}),
            ),
        )

GLOB = ToolDefinition(
            "glob",
            "Glob files recursively, max 100. Skip hidden/.git/symlinks. "
            "root=computer honors ignores; root=files overrides them. truncated=true: more/size limit.",
            GlobArguments,
            _glob,
            tool_type="shared",
            group="filesystem",
            label="Dateien suchen",
            icon="folder_open",
            actions=(_SESSION_FILES_READ, _FILESYSTEM_READ),
            alternative_action_groups=(
                frozenset({"session.files.read", "filesystem.read"}),
            ),
        )

GREP = ToolDefinition(
            "grep",
            "Regex or literal=true. Paths by default. content: hits. context>0 (lines/side) implies content only. "
            "count: matched lines/file. Max 100 rows, 2000 characters/line, 50 KiB. Skip .git/binary/symlinks. "
            "Dirs: root=computer skips hidden/ignored; root=files includes hidden, include glob overrides ignores. "
            "truncated=true: partial.",
            GrepArguments,
            _grep,
            tool_type="shared",
            group="filesystem",
            label="Dateiinhalte durchsuchen",
            icon="manage_search",
            actions=(_SESSION_FILES_READ, _FILESYSTEM_READ),
            alternative_action_groups=(
                frozenset({"session.files.read", "filesystem.read"}),
            ),
        )

PROVIDE_FILE = ToolDefinition(
            "provide_file",
            "For explicit file, download or ZIP requests, reference a file/folder with path or files with paths. "
            "Skip attachments already shown with downloads. Pass source paths, not a new archive: folders/lists "
            "become ZIPs on download. References open current files; no copy to session storage.",
            ProvideFileArguments,
            _provide_file,
            tool_type="shared",
            group="filesystem",
            label="Datei bereitstellen",
            icon="download",
            actions=(_FILE_PROVIDE,),
        )

RENDER_HTML = ToolDefinition(
    "render_html",
    "Show an interactive HTML view in chat, such as a filterable chart, calculator or simulation. "
    "Use fenced Mermaid for static diagrams and flows unless the user asks for HTML. "
    "Pass self-contained HTML with no external resources or sensitive data. Use --matoloop-surface, "
    "--matoloop-text, --matoloop-primary and --matoloop-font. Keep the page background transparent and "
    "padding small; avoid viewport-height layouts. Make the initial view meaningful without scripts.",
    RenderHtmlArguments, _render_html,
    group="media", label="Interaktive Ansicht", icon="web",
    actions=(_SESSION_FILES_WRITE,),
)

WRITE_FILE = ToolDefinition(
            "write_file",
            "Write a UTF-8 file; parents must exist. Use edit_file for partial changes. "
            "Set content or protected_content (value_ref parts), not both. "
            "For computer admin writes use elevated=true; sudo_password_ref is optional.",
            WriteFileArguments,
            _write_file,
            tool_type="shared",
            group="filesystem",
            label="Datei schreiben",
            icon="edit_document",
            actions=(_SESSION_FILES_WRITE, _FILESYSTEM_WRITE),
            alternative_action_groups=(
                frozenset({"session.files.write", "filesystem.write"}),
            ),
        )

EDIT_FILE = ToolDefinition(
            "edit_file",
            "Replace exact UTF-8 text. Match once unless replaceAll=true. Preserve indentation; omit line numbers. "
            "For each input choose plain text or its protected_ field (value_ref parts). "
            "For computer admin edits use elevated=true; sudo_password_ref is optional.",
            EditFileArguments,
            _edit_file,
            tool_type="shared",
            group="filesystem",
            label="Datei bearbeiten",
            icon="edit_note",
            actions=(_SESSION_FILES_WRITE, _FILESYSTEM_WRITE),
            alternative_action_groups=(
                frozenset({"session.files.write", "filesystem.write"}),
            ),
        )

CREATE_DIRECTORY = ToolDefinition(
            "create_directory",
            "Create one directory; its parent must exist.",
            CreateDirectoryArguments,
            _create_directory,
            tool_type="shared",
            group="filesystem",
            label="Ordner erstellen",
            icon="create_new_folder",
            actions=(_SESSION_FILES_WRITE, _FILESYSTEM_WRITE),
            alternative_action_groups=(
                frozenset({"session.files.write", "filesystem.write"}),
            ),
        )

DELETE_PATH = ToolDefinition(
            "delete_path",
            "Delete a path; recursive=true for non-empty directories. "
            "elevated=true: computer only; optional sudo_password_ref.",
            DeletePathArguments,
            _delete_path,
            tool_type="shared",
            group="filesystem",
            label="Pfad löschen",
            icon="delete_outline",
            actions=(_SESSION_FILES_DELETE, _FILESYSTEM_DELETE),
            alternative_action_groups=(
                frozenset({"session.files.delete", "filesystem.delete"}),
            ),
        )

COPY_PATH = ToolDefinition(
            "copy_path",
            "Copy a path to an exact new destination path; never overwrite.",
            CopyPathArguments,
            _copy_path,
            tool_type="shared",
            group="filesystem",
            label="Pfad kopieren",
            icon="content_copy",
            actions=(
                _SESSION_FILES_READ, _FILESYSTEM_READ,
                _SESSION_FILES_WRITE, _FILESYSTEM_WRITE,
            ),
            alternative_action_groups=(
                frozenset({"session.files.read", "filesystem.read"}),
                frozenset({"session.files.write", "filesystem.write"}),
            ),
        )

MOVE_PATH = ToolDefinition(
            "move_path",
            "Move a path to an exact new destination path; never overwrite.",
            MovePathArguments,
            _move_path,
            tool_type="shared",
            group="filesystem",
            label="Pfad verschieben",
            icon="drive_file_move",
            actions=(_FILESYSTEM_DELETE, _SESSION_FILES_WRITE, _FILESYSTEM_WRITE),
            alternative_action_groups=(
                frozenset({"session.files.write", "filesystem.delete"}),
                frozenset({"session.files.write", "filesystem.write"}),
            ),
        )

APPLY_PATCH = ToolDefinition(
            "apply_patch",
            "Apply one bounded patch to computer files in the current directory. Paths may be relative "
            "or absolute. Pass patchText using LF text enclosed by *** Begin Patch and "
            "*** End Patch. File headers are *** Add File: path (all lines prefixed +), "
            "*** Delete File: path (no body), or *** Update File: path. An update may include "
            "*** Move to: new-path immediately after its header, with or without content changes. "
            "Add/move destinations must not exist; parent directories must exist. "
            "In update hunks, prefix unchanged lines with a space, removals with -, additions with +. "
            "Separate hunks with @@; the first @@ is optional. @@ exact-line searches after that "
            "unique line. Exact matches take precedence. If none exist, the locator ignores "
            "surrounding spaces and tabs, and context ignores trailing spaces and tabs. "
            "Matches must be unique; hunks follow source order. Prefer small patches. "
            "Context-only hunks are allowed, but an update must change text or move the file. "
            "*** End of File anchors the last hunk at the file end. A hunk containing only + lines "
            "appends to the file, including an empty file; use context for other insertions. "
            "Example:\n*** Begin Patch\n*** Update File: app.py\n@@\n-old()\n+new()\n*** End Patch\n"
            "On file.patchIncomplete, reread affected source and destination paths before retrying; "
            "earlier changes may remain.",
            ApplyPatchArguments,
            _apply_patch,
            tool_type="computer",
            required_operation="filesystem.patch",
            group="filesystem",
            label="Patch anwenden",
            icon="difference",
            actions=(_FILESYSTEM_WRITE, _FILESYSTEM_DELETE),
            alternative_action_groups=(
                frozenset({"filesystem.write", "filesystem.delete"}),
            ),
        )

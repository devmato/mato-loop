"""Capture bounded PDF upload previews on their original user message."""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.media.attachments import (
    AttachmentError,
    AttachmentService,
    is_pdf_preview,
    is_pdf_upload,
)
from mato_loop_backend.media.pdf import PdfVisionHandler, initial_pdf_pages, render_pdf_page
from mato_loop_backend.media.processing import AttachmentProcessingError
from mato_loop_backend.models import ChatSession, Message, MessageAttachment
from mato_loop_backend.providers.base import (
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_IMAGES,
    ProviderError,
    ProviderImageInput,
)
from mato_loop_backend.settings.models import TrustLevel
from mato_loop_backend.web.fetch import WebFetchError

logger = logging.getLogger(__name__)

def _previews_for(source: MessageAttachment, attachments: list[MessageAttachment]) -> list[MessageAttachment]:
    return [preview for preview in attachments if is_pdf_preview(preview)
            and preview.metadata_json.get("sourceAttachmentIds") == [str(source.id)]
            and preview.metadata_json.get("sourceSha256") == source.sha256
            and preview.metadata_json.get("sourceFileRevision") == source.file_revision]


async def _store_previews(
    message: Message, service: AttachmentService, pages: list[tuple[MessageAttachment, int, bytes]],
) -> bool:
    # Optional writes use their own transaction: a storage or database failure must not
    # roll back state needed by the running turn. Do not hold the lock while rendering.
    async with AsyncSessionFactory() as db:
        session_id = message.session_id
        created = []
        try:
            locked = await db.scalar(select(ChatSession.id).join(Message).where(
                ChatSession.id == session_id, Message.id == message.id, Message.role == "user",
            ).with_for_update(of=ChatSession, nowait=True))
            if locked is None:
                return False
            existing = list((await db.scalars(select(MessageAttachment).where(
                MessageAttachment.message_id == message.id,
            ))).all())
            persisted = {source.id for source, _, _ in pages if _previews_for(source, existing)}
            for source, number, image in pages:
                if source.id not in persisted:
                    created.append(await service.create_pdf_preview(db, message, source, number, image))
            await db.commit()
        except BaseException:
            for preview in created:
                try:
                    await service.discard(preview, session_id)
                except (AttachmentError, OSError, RootFileError):
                    logger.warning("Could not discard uncommitted PDF upload preview")
            raise
        return bool(created or persisted)


async def prepare_pdf_attachments(
    message: Message | None,
    service: AttachmentService,
    *,
    ephemeral_images: dict[tuple[UUID, int, str, int], ProviderImageInput],
    supports_images: bool,
    trust: TrustLevel,
    handler: PdfVisionHandler | None,
) -> tuple[dict[str, dict], bool]:
    """Return text-model observations and whether the current attachments need reloading."""
    if message is None or (not supports_images and handler is None):
        return {}, False

    async def current(source: MessageAttachment) -> bool:
        try:
            await asyncio.to_thread(
                service.revision_path, message.session_id, source.file_root_id, source.file_id,
                source.file_revision, expected_sha256=source.sha256, require_current_revision=True,
            )
            return True
        except AttachmentError:
            return False

    notes = {}
    to_store = []
    remaining_count, remaining_bytes = MAX_PROVIDER_IMAGES, MAX_PROVIDER_IMAGE_BYTES
    for source in message.attachments:
        if remaining_count <= 0 or remaining_bytes <= 0:
            break
        if not is_pdf_upload(message, source):
            continue
        metadata = source.metadata_json or {}
        page_count = metadata.get("pageCount", 1)
        if type(page_count) is not int or page_count < 1:
            continue
        existing = _previews_for(source, message.attachments)
        if supports_images and existing:
            remaining_count -= len(existing)
            remaining_bytes -= sum(preview.size_bytes for preview in existing)
            continue

        rendered: list[tuple[int, bytes]] = []
        size = 0
        descriptions: dict = {}
        try:
            if existing:
                # Text models can send saved previews to the existing vision helper,
                # without reopening the original or regenerating missing preview bytes.
                for preview in existing[:remaining_count]:
                    number = preview.metadata_json.get("pageNumber")
                    if type(number) is not int or number not in initial_pdf_pages(page_count):
                        continue
                    if preview.size_bytes > remaining_bytes - size:
                        break
                    try:
                        image = await service.read_image(preview, message.session_id, current_only=True)
                    except AttachmentError:
                        continue
                    rendered.append((number, image))
                    size += len(image)
            else:
                data = await asyncio.to_thread(
                    service.read_source, source, message.session_id, require_current_revision=True,
                )
                for number in initial_pdf_pages(page_count)[:remaining_count]:
                    image = await asyncio.to_thread(render_pdf_page, data, number)
                    if len(image) > remaining_bytes - size:
                        break
                    rendered.append((number, image))
                    size += len(image)
            if supports_images:
                to_store.extend((source, number, image) for number, image in rendered)
            elif rendered and handler is not None:
                descriptions = await handler(rendered, trust == TrustLevel.PRIVATE, focus=message.content)
        except AttachmentError:
            pass
        except (AttachmentProcessingError, WebFetchError, ProviderError):
            descriptions = {"status": "visual_analysis_failed"}
        remaining_count -= len(rendered)
        remaining_bytes -= size
        if not supports_images and descriptions and (existing or await current(source)):
            notes[str(source.id)] = {
                "path": source.file_path,
                "pageCount": metadata.get("pageCount"),
                "previewPages": [number for number in descriptions if type(number) is int],
                "observations": descriptions,
                "note": "Only supplied visual observations provide visual coverage. Use read with pdf_pages for other pages.",
            }
    if not to_store:
        return notes, False
    try:
        # Let the managed write and commit settle before propagating run cancellation.
        write = asyncio.create_task(_store_previews(message, service, to_store))
        try:
            return notes, await asyncio.shield(write)
        except asyncio.CancelledError:
            try:
                await write
            except (AttachmentError, OSError, RootFileError, SQLAlchemyError):
                logger.warning("Could not store PDF upload previews during cancellation")
            raise
    except (AttachmentError, OSError, RootFileError, SQLAlchemyError) as exc:
        logger.warning("Could not store PDF upload previews (%s)", getattr(exc, "code", type(exc).__name__))
        for source, number, image in to_store:
            if await current(source):
                ephemeral_images[message.id, 0, str(source.id), number - 1] = ProviderImageInput(
                    0, image, trust.value, filename=f"{source.filename or 'PDF'}, page {number}",
                )
        return notes, False

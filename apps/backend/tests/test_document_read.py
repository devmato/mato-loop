import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from document_helpers import document_bytes, pdf_bytes
from tool_helpers import _context

from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.media.processing import document_mime_type
from mato_loop_backend.models import Message
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings import InstanceLimits, SettingsStore
from mato_loop_backend.tools import files
from mato_loop_backend.tools.arguments import ReadArguments


async def test_pdf_text_read_continues_at_first_unreturned_line_without_rendering(tmp_path, monkeypatch):
    context = _context(tmp_path, ToolCall("read-pdf", "read", {}))
    path = context.root_files.create_output_file("manual.pdf", pdf_bytes()).path
    context.pdf_images_enabled = True
    context.db.scalar.return_value = None
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    monkeypatch.setattr(files, "render_pdf_page", Mock(side_effect=AssertionError("Unexpected PDF rendering")))
    lines = [f"{index}: " + "x" * 2_500 for index in range(1, 8)]
    monkeypatch.setattr(files, "extract_pdf_pages", Mock(return_value=(
        ["\r\n".join(lines)], {"pageCount": 1, "imagePages": []},
    )))

    first = await files._read(ReadArguments(root="session", path=path), context)
    front = json.loads(first.content)
    second = await files._read(ReadArguments(root="session", path=path, offset=front["nextOffset"], limit=2), context)
    back = json.loads(second.content)

    assert (
        front["content"].split("\n") + back["content"].split("\n"),
        front["nextOffset"], front["hasMore"], back["nextOffset"], back["hasMore"],
        front["truncatedLines"] + back["truncatedLines"], first.attachments + second.attachments,
    ) == (["--- Page 1 ---", *(line[:2_000] for line in lines)], 7, True, None, False, list(range(2, 9)), ())


async def _upload(context, format):
    message = Message(id=uuid4(), session_id=context.session.id, role="user")
    service = AttachmentService(context.root_files.session_storage)
    context.db.scalar.return_value = context.session
    return await service.create_attachment(
        context.db, message, document_bytes(format), document_mime_type(format),
        kind="document", filename=f"manual.{format}", position=0,
    )


@pytest.mark.parametrize("format,expected", [("docx", "Sicherer DOCX-Inhalt"), ("pdf", "--- Page 1 ---")])
async def test_read_uses_verified_upload_text(tmp_path, monkeypatch, format, expected):
    context = _context(tmp_path, ToolCall("read-upload", "read", {}))
    attachment = await _upload(context, format)
    context.db.scalar.return_value = attachment
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(files, "extract_pdf_pages", Mock(side_effect=AssertionError("Unexpected raw extraction")))

    result = await files._read(ReadArguments(root="session", path=attachment.file_path, limit=1), context)

    assert json.loads(result.content)["content"] == expected


async def test_read_does_not_use_upload_text_after_selected_revision_changes(tmp_path, monkeypatch):
    context = _context(tmp_path, ToolCall("read-upload", "read", {}))
    attachment = await _upload(context, "docx")
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))

    def select_previous_revision(_statement):
        # Restore the same bytes as a distinct revision during the metadata lookup.
        with context.root_files.open_file("session", attachment.file_path) as source:
            original = source.read()
        context.root_files.append_output_revision(attachment.file_id, b"\xff")
        context.root_files.append_output_revision(attachment.file_id, original)
        return attachment

    context.db.scalar.side_effect = select_previous_revision
    with pytest.raises(RootFileError) as error:
        await files._read(ReadArguments(root="session", path=attachment.file_path), context)

    assert error.value.code == "file.invalidEncoding"

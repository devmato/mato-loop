import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from document_helpers import document_bytes, pdf_bytes
from tool_helpers import _context

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.media_analysis import ResolvedAnalysisModel
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.media import processing
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.media.processing import document_mime_type
from mato_loop_backend.models import Message
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings import AiSettings, InstanceLimits, SettingsStore
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig
from mato_loop_backend.tools import files, media
from mato_loop_backend.tools.arguments import ReadArguments


async def test_pdf_text_read_continues_at_first_unreturned_line_without_rendering(tmp_path, monkeypatch):
    context = _context(tmp_path, ToolCall("read-pdf", "read", {}))
    path = context.root_files.create_output_file("manual.pdf", pdf_bytes()).path
    context.media.pdf_images_enabled = True
    context.db.scalar.return_value = None
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    monkeypatch.setattr(files, "render_pdf_page", Mock(side_effect=AssertionError("Unexpected PDF rendering")))
    lines = [f"{index}: " + "x" * 2_500 for index in range(1, 8)]
    monkeypatch.setattr(processing, "extract_pdf_pages", Mock(return_value=(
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
    message = Message(id=uuid4(), session_id=context.session.id, role="user", trust_level="private")
    service = AttachmentService(context.root_files.session_storage)
    context.db.scalar.return_value = context.session
    attachment = await service.create_attachment(
        context.db, message, document_bytes(format), document_mime_type(format),
        kind="document", filename=f"manual.{format}", position=0,
    )
    attachment.message = message
    return attachment


@pytest.mark.parametrize("format,selection,kinds", [
    ("docx", {}, ["document"]), ("pdf", {}, ["document"]), ("pdf", {"offset": 1}, []),
    ("pdf", {"limit": 1}, []), ("pdf", {"pdf_pages": [1]}, ["image"]),
])
async def test_native_document_read_respects_selection(tmp_path, monkeypatch, format, selection, kinds):
    context = _context(tmp_path, ToolCall("read-upload", "read", {}))
    attachment = await _upload(context, format)
    context.db.scalar.return_value = attachment
    provider = LlmProviderConfig(name="Model", adapter_type="openai-compatible", config={"api_type": "responses"})
    model = ModelConfig(provider_id=provider.id, model_id="docs", input_modalities={"image", "pdf", "office"})
    context.model_id = model.id
    context.media.chat_target = ResolvedAnalysisModel(provider, model)
    context.media.pdf_images_enabled = True
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(files.tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    monkeypatch.setattr(media, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))

    result = await files._read(ReadArguments(root="session", path=attachment.file_path, **selection), context)

    assert not result.is_error, result.content
    assert [(a.kind, a.presentation) for a in result.attachments] == [(kind, "internal") for kind in kinds]
    info = json.loads(result.content)["media"]
    assert (info["type"], info["delivery"]) == ("pdf" if format == "pdf" else "office", "fallback" if selection else "native")
    if not selection:
        preview, = result.attachments
        service = AttachmentService(context.root_files.session_storage, run_id=context.run_id)
        context.db.scalar.side_effect = [context.session, attachment]
        alias = await service.create_reference(
            context.db, Message(id=uuid4(), role="tool", session_id=context.session.id),
            file_root_id=preview.file_root_id, file_id=preview.file_id, file_revision=preview.file_revision,
            file_path=preview.file_path, filename=preview.filename, position=0, category=preview.category,
            mime_type=preview.mime_type, metadata={**preview.metadata, "toolOutputPresentation": preview.presentation},
        )
        assert (alias.file_id, alias.metadata_json["mediaInput"]) == (attachment.file_id, attachment.metadata_json["mediaInput"])


async def test_internal_document_uses_the_authorized_extraction(tmp_path, monkeypatch):
    context = _context(tmp_path, ToolCall("read", "read", {}))
    path = context.root_files.create_output_file("manual.pdf", pdf_bytes()).path
    provider = LlmProviderConfig(name="Model", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="docs", input_modalities={"pdf"})
    context.model_id = model.id
    context.media.chat_target = ResolvedAnalysisModel(provider, model)
    context.db.scalar.return_value = None
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(files.tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    monkeypatch.setattr(media, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    result = await files._read(ReadArguments(root="session", path=path), context)
    preview, = result.attachments
    monkeypatch.setattr("mato_loop_backend.media.attachments.process_attachment", Mock(side_effect=AssertionError("Duplicate extraction")))
    service = AttachmentService(context.root_files.session_storage, settings=InstanceLimits(), run_id=context.run_id)
    context.db.scalar.return_value = context.session
    saved = await service.create_attachment(
        context.db, Message(id=uuid4(), role="tool", session_id=context.session.id), preview.data, preview.mime_type,
        kind=preview.kind, filename=preview.filename, position=0, category=preview.category, purpose="artifact",
        metadata={"toolOutputPresentation": preview.presentation}, processed_document=preview.processed_document,
    )
    assert saved.metadata_json["pageCount"] == 1


@pytest.mark.parametrize("format,expected", [("docx", "Sicherer DOCX-Inhalt"), ("pdf", "--- Page 1 ---")])
async def test_read_uses_verified_upload_text(tmp_path, monkeypatch, format, expected):
    context = _context(tmp_path, ToolCall("read-upload", "read", {}))
    attachment = await _upload(context, format)
    context.db.scalar.return_value = attachment
    monkeypatch.setattr(files.tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(files, "process_attachment", Mock(side_effect=AssertionError("Unexpected raw extraction")))

    result = await files._read(ReadArguments(root="session", path=attachment.file_path, limit=1), context)

    payload = json.loads(result.content)
    assert (payload["content"], payload["media"]["method"]) == (expected, "text_extraction")

    call = Message(id=uuid4(), session_id=context.session.id, role="assistant", content="",
                   tool_calls=[{"id": "read-upload", "name": "read", "arguments": {}}])
    item = Message(id=uuid4(), session_id=context.session.id, role="tool", tool_call_id="read-upload",
                   content=result.content, provider_data={"_matoloop": {
                       **result.metadata, "codingPreviewV1": True, "compactResultV2": "", "contextPreviewCharacters": 420,
                   }})
    preview = json.loads(ContextManager.project_fixture("System", [call, item])[-1]["content"])
    assert (preview["media"], preview["toolResultReference"]["arguments"]["message_id"]) == (payload["media"], str(item.id))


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

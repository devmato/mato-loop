from __future__ import annotations

import json
import stat
import subprocess
import wave
import zipfile
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from document_helpers import document_bytes, pdf_bytes
from sqlalchemy.ext.asyncio import AsyncSession

import mato_loop_backend.agent.pdf_attachments as pdf_attachments
import mato_loop_backend.media.attachments as media_attachments
import mato_loop_backend.media.processing as media_processing
from mato_loop_backend.agent.pdf_attachments import prepare_pdf_attachments
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.media.attachments import (
    AttachmentError,
    AttachmentService,
    classify_attachment,
)
from mato_loop_backend.models import ChatSession, Message
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.settings import InstanceLimits, TrustLevel


def wav_bytes(*, frames: int = 80, sample_rate: int = 8_000) -> bytes:
    buffer = BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        audio.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("signature", "mime_type", "filename", "expected_mime"),
    [
        (b"ID3data", "application/octet-stream", "audio.mp3", "audio/mpeg"),
        (b"\xff\xf1data", "audio/aac", "audio.aac", "audio/aac"),
        (b"OggSdata", "audio/ogg", "audio.ogg", "audio/ogg"),
        (b"fLaCdata", "audio/flac", "audio.flac", "audio/flac"),
    ],
)
def test_common_compressed_audio_is_classified(
    signature: bytes, mime_type: str, filename: str, expected_mime: str
) -> None:
    attachment = classify_attachment(signature, mime_type, filename)

    assert attachment.kind == "audio"
    assert attachment.mime_type == expected_mime


@pytest.mark.parametrize(
    ("data", "mime_type", "filename", "media_format", "expected_mime"),
    [
        (b"\x1aE\xdf\xa3data", "audio/webm", "audio.webm", "webm", "audio/webm"),
        (b"\x00\x00\x00\x18ftypM4A data", "audio/mp4", "audio.m4a", "mp4", "audio/mp4"),
    ],
)
def test_audio_only_mp4_and_webm_are_classified_by_streams(
    monkeypatch,
    data: bytes,
    mime_type: str,
    filename: str,
    media_format: str,
    expected_mime: str,
) -> None:
    from mato_loop_backend.media.video_processing import MediaInfo

    monkeypatch.setattr(
        media_attachments,
        "probe_media",
        lambda _data: MediaInfo(media_format, f"video/{media_format}", 1_000, None, None, None, 0),
    )

    attachment = classify_attachment(data, mime_type, filename)

    assert (attachment.kind, attachment.mime_type) == ("audio", expected_mime)


def test_video_stream_wins_over_audio_mime_and_webm_signature(monkeypatch) -> None:
    from mato_loop_backend.media.video_processing import MediaInfo

    monkeypatch.setattr(
        media_attachments,
        "probe_media",
        lambda _data: MediaInfo("webm", "video/webm", 1_000, 640, 360, 0, 1),
    )

    attachment = classify_attachment(b"\x1aE\xdf\xa3data", "audio/webm", "clip.webm")

    assert (attachment.kind, attachment.mime_type) == ("video", "video/webm")


@pytest.mark.parametrize("document_format", ["pdf", "docx", "xlsx", "pptx"])
def test_modern_documents_are_classified_and_extracted(document_format: str) -> None:
    data = document_bytes(document_format)
    attachment = classify_attachment(data, "application/octet-stream", f"datei.{document_format}")

    result = media_processing.process_attachment(
        data,
        kind=attachment.kind,
        mime_type=attachment.mime_type,
        filename=attachment.filename or "datei",
    )

    assert attachment.kind == "document"
    assert result is not None
    assert result.format == document_format
    assert "content.txt" in result.derived_files
    if document_format in {"docx", "pptx"}:
        assert b"Sicherer" in result.derived_files["content.txt"]
    if document_format == "xlsx":
        assert b"MatoLoop" in result.derived_files["content.txt"]


@pytest.mark.parametrize(
    "supports_images,page_count,quota_failure",
    [(True, 2, False), (False, 2, False), (True, 9, False), (True, 2, True)],
)
async def test_pdf_upload_preview_persists_images_or_uses_vision(
    tmp_path, monkeypatch, supports_images, page_count, quota_failure,
):
    session = ChatSession(id=uuid4(), user_id=uuid4())
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session.id)
    service = AttachmentService(storage)
    message = Message(id=uuid4(), session_id=session.id, role="user", content="Erkläre das Diagramm")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = session
    original_pdf = pdf_bytes(pages=page_count)
    attachment = await service.create_attachment(
        db, message, original_pdf, "application/pdf", kind="document",
        filename="diagram.pdf", position=0, metadata={"pdfPreview": True, "sourceFileRevision": 100},
    )
    message.attachments = [attachment]
    expected = list(range(1, page_count + 1)) if page_count <= 4 else [1]
    vision = AsyncMock(return_value={number: "A diagram" for number in expected})
    db.scalar.side_effect = [session.id, *[value for i in range(len(expected)) for value in (session, i)]]
    db.scalars.return_value = Mock(all=lambda: [attachment])
    monkeypatch.setattr(pdf_attachments, "AsyncSessionFactory", lambda: nullcontext(db))
    ephemeral = {}
    options = dict(supports_images=supports_images, trust=TrustLevel.PRIVATE, handler=vision, ephemeral_images=ephemeral)
    if quota_failure:
        write_page = service.create_pdf_preview

        async def write_with_quota(db, message, source, number, image):
            if number == 2:
                raise AttachmentError("attachment.userQuotaExceeded")
            return await write_page(db, message, source, number, image)

        monkeypatch.setattr(service, "create_pdf_preview", write_with_quota)

    context, stored = await prepare_pdf_attachments(message, service, **options)
    if quota_failure:
        assert (context, stored) == ({}, False)
        assert [item.filename for item in ephemeral.values() if item.data] == [f"diagram.pdf, page {n}" for n in expected]
        db.commit.assert_not_awaited()
        preview = db.add.call_args.args[0]
        with pytest.raises(AttachmentError, match="attachment.notFound"):
            await service.read_image(preview, session.id, current_only=True)
        return
    assert not ephemeral
    files = RootFileService(session.id, session_storage=storage)
    files.append_output_revision(attachment.file_id, pdf_bytes(pages=3))
    if not supports_images:
        assert not stored and db.add.call_count == 1 and vision.await_count == 1
        assert context[str(attachment.id)]["previewPages"] == expected
        files.append_output_revision(attachment.file_id, original_pdf)
        assert await prepare_pdf_attachments(message, service, **options) == ({}, False)
        return

    assert stored and not context and vision.await_count == 0
    previews = [call.args[0] for call in db.add.call_args_list[1:]]
    message.attachments.extend(previews)
    assert "pdfPreview" not in attachment.metadata_json and "sourceFileRevision" not in attachment.metadata_json
    assert [preview.metadata_json["pageNumber"] for preview in previews] == expected
    assert [item["id"] for item in message_payload(message)["attachments"]] == [str(attachment.id)]

    read = Mock(wraps=service.read_source)
    monkeypatch.setattr(service, "read_source", read)
    assert await prepare_pdf_attachments(message, service, **options) == ({}, False)
    read.assert_not_called()
    for preview in previews:
        assert await service.read_image(preview, session.id, current_only=True)
    files.delete_path("session", attachment.file_path, recursive=False)
    for preview in previews:
        with pytest.raises(AttachmentError, match="attachment.notFound"):
            await service.read_image(preview, session.id, current_only=True)


def test_claimed_corrupt_readable_formats_are_not_downgraded_to_generic_files() -> None:
    claimed = classify_attachment(b"kaputt", "application/pdf", "bericht.pdf")
    assert claimed.kind == "document"
    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidDocument"):
        media_processing.process_attachment(
            claimed.data,
            kind=claimed.kind,
            mime_type=claimed.mime_type,
            filename=claimed.filename or "bericht.pdf",
        )

    with pytest.raises(AttachmentError, match="attachment.invalidText"):
        classify_attachment(b"ungueltig\xff", "text/plain", "notiz.txt")


def test_text_character_limit_has_a_specific_error() -> None:
    limits = media_processing.AttachmentProcessingLimits(max_extracted_characters=3)

    with pytest.raises(
        media_processing.AttachmentProcessingError, match="attachment.textTooLarge"
    ):
        media_processing.process_attachment(
            b"four",
            kind="text",
            mime_type="text/csv",
            filename="logs.csv",
            limits=limits,
        )


def test_ooxml_zip_bomb_ratio_is_rejected_before_parsing() -> None:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "types")
        archive.writestr("word/document.xml", "x" * 2_000_000)

    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidDocument"):
        media_processing.process_attachment(
            buffer.getvalue(),
            kind="document",
            mime_type=(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
            filename="bombe.docx",
        )


def test_document_character_limit_is_enforced(monkeypatch) -> None:
    monkeypatch.setattr(media_processing, "MAX_EXTRACTED_CHARACTERS", 10)

    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidDocument"):
        media_processing.process_attachment(
            document_bytes("docx"),
            kind="document",
            mime_type=(
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            ),
            filename="lang.docx",
        )


def test_pdf_page_limit_is_enforced(monkeypatch) -> None:
    monkeypatch.setattr(media_processing, "MAX_PDF_PAGES", 0)

    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidDocument"):
        media_processing.process_attachment(
            document_bytes("pdf"),
            kind="document",
            mime_type="application/pdf",
            filename="lang.pdf",
        )


def test_empty_password_pdf_is_extracted() -> None:
    pages, metadata = media_processing.extract_pdf_pages(pdf_bytes(password=""))

    assert pages == [""]
    assert metadata["pageCount"] == 1


def test_password_protected_pdf_is_rejected() -> None:
    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidDocument"):
        media_processing.extract_pdf_pages(pdf_bytes(password="secret"))


def test_large_pdf_manual_is_within_page_limit() -> None:
    pages, metadata = media_processing.extract_pdf_pages(pdf_bytes(pages=627))

    assert len(pages) == 627
    assert metadata["pageCount"] == 627


def test_compressed_audio_duration_limit_is_checked_before_conversion(monkeypatch) -> None:
    calls = 0

    def run_media(command: list[str], _data: bytes, _timeout: int):
        nonlocal calls
        calls += 1
        payload = {
            "streams": [{"codec_type": "audio", "channels": 1, "sample_rate": "8000"}],
            "format": {"duration": "3600.1"},
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload).encode(), b"")

    monkeypatch.setattr(media_processing, "_run_media", run_media)

    with pytest.raises(media_processing.AttachmentProcessingError, match="attachment.invalidAudio"):
        media_processing.process_attachment(
            b"ID3too-long",
            kind="audio",
            mime_type="audio/mpeg",
            filename="lang.mp3",
        )
    assert calls == 1


@pytest.mark.parametrize("voice_message", [False, True])
async def test_compressed_audio_stores_only_original_and_converts_on_read(
    tmp_path: Path, monkeypatch, voice_message
) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    service = AttachmentService(sessions)
    message = Message(id=uuid4(), session_id=session_id, role="user", content="Audio")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [
        ChatSession(id=session_id, user_id=uuid4(), title="Test"),
        None,
    ]
    derived_wav = wav_bytes(frames=160, sample_rate=16_000)

    def run_media(command: list[str], _data: bytes, _timeout: int):
        if command[0] == "ffprobe":
            payload = {
                "streams": [
                    {"codec_type": "audio", "channels": 1, "sample_rate": "8000"}
                ],
                "format": {"duration": "0.01"},
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(payload).encode(), b"")
        return subprocess.CompletedProcess(command, 0, b"\x00\x00" * 160, b"")

    monkeypatch.setattr(media_processing, "_run_media", run_media)
    original = b"ID3compressed-test-audio"

    attachment = await service.create_attachment(
        db,
        message,
        original,
        "audio/mpeg",
        kind="audio",
        filename="aufnahme.mp3",
        metadata={"voiceMessage": voice_message, "companionFileId": str(uuid4())},
    )

    metadata = attachment.metadata_json
    root_files = RootFileService(session_id, session_storage=sessions)
    assert not any(key.startswith(("companion", "derived")) for key in metadata)
    source_path = root_files.revision_path(attachment.file_id, attachment.file_revision)
    assert source_path.read_bytes() == original
    assert stat.S_IMODE(source_path.stat().st_mode) == 0o600
    before = sorted(sessions.session_path(session_id).rglob("*"))
    assert await service.read_audio(attachment, session_id) == derived_wav
    assert sorted(sessions.session_path(session_id).rglob("*")) == before
    assert not list(sessions.session_path(session_id).rglob("*.wav"))

    attachment.duration_ms += 1
    with pytest.raises(AttachmentError, match="attachment.notFound"):
        await service.read_audio(attachment, session_id)
    attachment.duration_ms -= 1
    source_path.write_bytes(b"manipuliert")
    with pytest.raises(AttachmentError, match="attachment.notFound"):
        await service.read_audio(attachment, session_id)

    await service.discard(attachment, session_id)
    assert not source_path.exists()
    assert not (sessions.session_path(session_id) / "files" / attachment.file_path).exists()


async def test_invalid_compressed_audio_is_rejected_without_persisted_files(
    tmp_path: Path, monkeypatch
) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    service = AttachmentService(sessions)
    message = Message(id=uuid4(), session_id=session_id, role="user", content="Audio")
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(
        media_processing,
        "_run_media",
        lambda command, data, timeout: subprocess.CompletedProcess(command, 1, b"", b"invalid"),
    )

    with pytest.raises(AttachmentError, match="attachment.invalidAudio"):
        await service.create_attachment(
            db,
            message,
            b"ID3invalid",
            "audio/mpeg",
            kind="audio",
            filename="kaputt.mp3",
        )
    assert list((sessions.session_path(session_id) / "files").iterdir()) == []


async def test_user_quota_includes_revision_storage(tmp_path: Path) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    service = AttachmentService(sessions, settings=InstanceLimits(user_quota_mib=1))
    message = Message(id=uuid4(), session_id=session_id, role="user", content="Text")
    db = AsyncMock(spec=AsyncSession)
    session = ChatSession(id=session_id, user_id=uuid4(), title="Test")
    sessions.register_owner(session_id, session.user_id)
    db.scalar.side_effect = [session]

    with pytest.raises(AttachmentError, match="attachment.userQuotaExceeded"):
        await service.create_attachment(
            db,
            message,
            b"x" * 600_000,
            "text/plain",
            kind="text",
            filename="lang.txt",
            position=0,
        )
    assert list((sessions.session_path(session_id) / "files").iterdir()) == []


@pytest.mark.parametrize("category", ["generated", "downloaded"])
async def test_audio_artifact_stores_only_original_revision(
    tmp_path: Path, monkeypatch, category
) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    service = AttachmentService(sessions)
    message = Message(id=uuid4(), session_id=session_id, role="tool", content="Audio")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [
        ChatSession(id=session_id, user_id=uuid4(), title="Test"),
        None,
    ]
    derived_wav = wav_bytes(frames=160, sample_rate=16_000)

    def run_media(command: list[str], _data: bytes, _timeout: int):
        if command[0] == "ffprobe":
            payload = {
                "streams": [
                    {"codec_type": "audio", "channels": 1, "sample_rate": "8000"}
                ],
                "format": {"duration": "0.01"},
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(payload).encode(), b"")
        return subprocess.CompletedProcess(command, 0, b"\x00\x00" * 160, b"")

    monkeypatch.setattr(media_processing, "_run_media", run_media)
    original = b"ID3generated-audio"

    attachment = await service.create_attachment(
        db,
        message,
        original,
        "audio/mpeg",
        kind="audio",
        filename="aufnahme.mp3",
        category=category,
        purpose="artifact",
    )

    assert attachment.file_id is not None
    assert attachment.file_revision == 1
    metadata = attachment.metadata_json
    assert not any(key.startswith(("companion", "derived")) for key in metadata)
    root_files = RootFileService(session_id, session_storage=sessions)
    assert root_files.revision_path(attachment.file_id, 1).read_bytes() == original
    assert await service.read_audio(attachment, session_id) == derived_wav
    assert not list(sessions.session_path(session_id).rglob("*.wav"))

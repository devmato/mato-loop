import json
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    _SUMMARY_EVIDENCE_MARKER,
    CHECKPOINT_HEADER,
    SKILL_CHECKPOINT_MARKER,
    _tool_result_page,
    message_dict,
)
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.media.attachments import AttachmentService, latest_media_references
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ContextSummary,
    Message,
    MessageAttachment,
)
from mato_loop_backend.providers.openai_compatible import _chat_body
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.sessions import fork
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import InstanceLimits
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


def _fork_db(source, messages, summaries=(), runs=()):
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [source, False, False, *([None] if source.project_id else [])]
    db.scalars.side_effect = [Mock(all=Mock(return_value=rows)) for rows in (runs, messages, summaries)]
    return db


@pytest.mark.parametrize("project", [False, True])
@pytest.mark.parametrize("failure", [None, "flush", "commit", "symlink", "quota"])
async def test_fork_copies_conversation_and_files_and_handles_transaction_failures(tmp_path, monkeypatch, project, failure):
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4() if project else None
    storage = SessionStorage(tmp_path / "sessions")
    root = storage.provision(session_id, project_id, user_id=user_id)
    original_file = root / "files" / "note.txt"
    source_files = RootFileService(session_id, project_id=project_id, session_storage=storage)
    source_files.write_file("session", "note.txt", "original")
    revision = source_files.working_revision("note.txt")
    source_files.write_file("session", "note.txt", "updated", mode="replace", expected_sha256=revision.sha256)
    now = datetime.now(UTC)
    source = ChatSession(id=session_id, user_id=user_id, project_id=project_id, title="Source",
                         trust_level="private", private_integration_data_used=True,
                         preferred_execution_agent_id=uuid4(), current_directory="/worktree",
                         workspace_mode="worktree", coding_workspace={"mode": "worktree"})
    first, second, direct, result = sorted(uuid4() for _ in range(4))
    run_id = str(uuid4())
    messages = [
        Message(id=first, session_id=session_id, role="user", content=f"Keep session {session_id} and message {first} unchanged.", created_at=now,
                generation_status="completed", provider_data={"_matoloop": {"contextUpdates": [
                    {"key": "upload excerpt", "anchor": str(first), "binding": {"provider": "test"}, "wire": "Saved excerpt"},
                ]}}, attachments=[MessageAttachment(
                    id=uuid4(), message_id=first, filename="note.txt", position=0, kind="text", category="user_upload",
                    purpose="attachment", processing_status="ready", mime_type="text/plain", size_bytes=revision.size_bytes,
                    sha256=revision.sha256, file_root_id=session_id, file_id=revision.file_id, file_revision=revision.revision,
                    file_path=revision.path, metadata_json=AttachmentService._companion_metadata(session_id, revision),
                )]),
        Message(id=second, session_id=session_id, role="assistant", content="Done", created_at=now,
                generation_status="completed", attachments=[], tool_calls=[{
                    "id": "call", "name": "shell_run", "arguments": {"command": f"echo {session_id}"},
                }], provider_data={"_matoloop": {"runId": run_id, "fileActions": [{
                    "root": "session", "rootIdentity": str(session_id), "filename": "note.txt", "path": "note.txt",
                }]}}),
        Message(id=direct, session_id=session_id, role="user", content="Keep going", created_at=now,
                generation_status="completed", provider_data={"_matoloop": {"continuationRunId": run_id,
                                                                          "deferredMessageIds": [str(second)]}}),
        Message(id=result, session_id=session_id, role="tool", content='{"exitCode":0}', created_at=now,
                tool_call_id="call", generation_status="completed", provider_data={"_matoloop": {"runId": run_id}}),
    ]
    summary = ContextSummary(id=uuid4(), session_id=session_id, covered_through_message_id=first,
                             content=f"Facts\nKeep {session_id} unchanged.\n## Source message IDs\n{first}\n", created_at=now)
    fallback_prefix = "Goal\nContinue\n\nFacts and earlier context\n"
    fallback = ContextSummary(id=uuid4(), session_id=session_id, covered_through_message_id=result,
                              content=fallback_prefix + _SUMMARY_EVIDENCE_MARKER + f'{{"messageId":"{result}"}}',
                              created_at=now, is_fallback=True)
    db = _fork_db(source, messages, [summary, fallback])
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    limits = InstanceLimits(user_quota_mib=1 if failure == "quota" else None)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=limits))
    if failure:
        if failure == "flush":
            db.flush.side_effect = [None, RuntimeError("Database transaction failed")]
        elif failure == "commit":
            db.commit.side_effect = RuntimeError("Database transaction failed")
        elif failure == "symlink":
            (root / "files" / "escape").symlink_to(tmp_path)
        elif failure == "quota":
            (root / "files" / "large.bin").write_bytes(b"x" * 1024 * 1024)
        error = {"symlink": "file.symlinkForbidden", "quota": "file.userQuotaExceeded"}.get(failure)
        with pytest.raises(SessionServiceError if error else RuntimeError, match=error or "Database transaction failed"):
            await fork.fork_session(db, session_id, user_id)
        target = db.add.call_args_list[0].args[0]
        assert (storage.session_path(target.id, project_id=project_id).exists(), original_file.read_text()) == (failure == "commit", "updated")
        return
    target = await fork.fork_session(db, session_id, user_id)
    stored = [call.args[0] for call in db.add.call_args_list]
    copied_messages = [item for item in stored if isinstance(item, Message)]
    copied_attachment = next(item for item in stored if isinstance(item, MessageAttachment))
    copied_summary = next(item for item in stored if isinstance(item, ContextSummary))
    copied_fallback = next(item for item in stored if isinstance(item, ContextSummary) and item.is_fallback)
    projection = ContextManager.project_fixture("System", copied_messages, replay_destination={"provider": "test"})
    assert [row["role"] for row in projection] == ["system", "user", "user", "user", "assistant", "tool"]
    assert projection[2]["content"] == "Saved excerpt"
    target_files = storage.session_path(target.id, project_id=project_id) / "files"
    assert (
        target.title, target.title_generation_status,
        target.project_id, target.current_directory, target.coding_workspace, target.trust_level,
        bool(target.private_integration_data_used), copied_summary.covered_through_message_id,
        copied_summary.content, copied_messages[0].id < copied_messages[1].id,
        copied_messages[0].content, copied_messages[1].tool_calls,
        copied_messages[1].provider_data["_matoloop"]["fileActions"],
        copied_attachment.file_root_id, copied_attachment.message_id, (target_files / "note.txt").read_text(), original_file.read_text(),
        [item["content"] for item in projection if item["role"] == "tool"], copied_fallback.content,
    ) == ("Kopie: Source", "pending", project_id, "/worktree", {"mode": "worktree"}, "private", False, copied_messages[0].id,
          f"Facts\nKeep {session_id} unchanged.\n## Source message IDs\n{copied_messages[0].id}\n", True,
           messages[0].content, messages[1].tool_calls,
          [{"root": "session", "rootIdentity": str(target.id), "filename": "note.txt", "path": "note.txt"}],
          target.id, copied_messages[0].id, "updated", "updated", [messages[-1].content],
          fallback_prefix + _SUMMARY_EVIDENCE_MARKER + f'{{"messageId":"{copied_messages[-1].id}"}}')
    storage.remove_session(session_id, project_id)
    assert AttachmentService(storage).read_derived_text(copied_attachment, target.id) == "original"


@pytest.mark.parametrize(("saved", "expected"), [
    ({"relative": "drafts"}, {"relative": "drafts"}),
    ({"relative": "missing"}, None),
    ({"path": "/drafts", "binding": "a" * 64}, None),
])
async def test_fork_inherits_only_copied_session_directories(tmp_path, monkeypatch, saved, expected):
    source = ChatSession(id=uuid4(), user_id=uuid4(), title="Source", files_directory=deepcopy(saved))
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(source.id, user_id=source.user_id)
    RootFileService(source.id, session_storage=storage).create_directory("session", "drafts")
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))

    target = await fork.fork_session(_fork_db(source, []), source.id, source.user_id)

    assert (target.files_directory, source.files_directory) == (expected, saved)


async def test_fork_projects_reauthorized_skill_checkpoint_as_active(tmp_path, monkeypatch):
    user_id, session_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    result = Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="load",
                     content='{"loaded":true}', created_at=now, attachments=[])
    authorized = '{"authorizedSkill":{"instructions":"Use this skill when relevant."}}'
    header = {"skillCheckpoint": {"wire": f"[Host skill checkpoint]\n{authorized}\n[End host skill checkpoint]",
                                  "binding": {}, "skills": {str(result.id): result.tool_call_id}}}
    summary = ContextSummary(id=uuid4(), session_id=session_id, covered_through_message_id=result.id,
                             content=CHECKPOINT_HEADER + json.dumps(header) + "\n<summary>History</summary>",
                             created_at=now)
    db = _fork_db(ChatSession(id=session_id, user_id=user_id, title="Source"), [result], [summary])
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id, user_id=user_id)
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))

    await fork.fork_session(db, session_id, user_id)

    _, copied_result, copied_summary = [call.args[0] for call in db.add.call_args_list]
    projected = ContextManager.project_fixture("System", [], summary=copied_summary,
                                               available_records=[copied_result], skill_results={copied_result.id: authorized})
    assert next(item["_host_inactive_checkpoint_skills"] for item in projected if SKILL_CHECKPOINT_MARKER in item) == []


@pytest.mark.parametrize("delivery", ["tool", "host"])
async def test_fork_removes_background_shell_job_references_and_output(tmp_path, monkeypatch, delivery):
    user_id, session_id, job_id = uuid4(), uuid4(), str(uuid4())
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id, user_id=user_id)
    output = "Source-only job log"
    messages = [
        Message(id=uuid4(), session_id=session_id, role="assistant", content="", attachments=[],
                tool_calls=[{"id": "launch", "name": "shell_run", "arguments": {}}]),
        Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="launch", attachments=[],
                content=json.dumps({"jobId": job_id, "status": "running"}), provider_data={"_matoloop": {
                    "toolName": "shell_run", "shellExecution": {"id": job_id},
                }}),
        Message(id=uuid4(), session_id=session_id, role="assistant", content="", attachments=[],
                tool_calls=[{"id": "inspect", "name": "shell_job", "arguments": {"action": "status", "job_id": job_id}}]),
        Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="inspect", attachments=[],
                content=json.dumps({"output": {"stdout": output}})),
        Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="read", attachments=[],
                content=json.dumps({"toolName": "shell_job", "content": output}),
                provider_data={"_matoloop": {"toolName": "session_tool_result_read"}}),
    ]
    if delivery == "host":
        messages = [Message(id=uuid4(), session_id=session_id, role="assistant", content=output, provider_data={
            "_matoloop": {"origin": "host", "shellJobSessionId": str(session_id),
                          "shellJobResults": [{"id": job_id, "output": {"stdout": output}}]},
        })]
    messages.insert(0, Message(id=uuid4(), session_id=session_id, role="user", content="Inspect the job."))
    for message in messages:
        message.created_at = datetime.now(UTC)
    summaries = [ContextSummary(id=uuid4(), session_id=session_id, covered_through_message_id=row.id,
                                content=text, created_at=datetime.now(UTC)) for row, text in (
        (messages[0], "Safe history"), (messages[-1], f"<summary>{job_id}</summary>\n<recent-context>\n{output}"),
    )]
    db = _fork_db(ChatSession(id=session_id, user_id=user_id, title="Source"), messages, summaries)
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))

    await fork.fork_session(db, session_id, user_id)

    copied = [call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], Message)]
    payload = json.dumps([(item.content, item.tool_calls, item.provider_data) for item in copied])
    assert not any(value in payload for value in (job_id, output, "shellExecution"))
    assert [call.args[0].content for call in db.add.call_args_list if isinstance(call.args[0], ContextSummary)] == ["Safe history"]


async def test_nested_readback_keeps_serialized_history_after_successive_forks_and_reload(tmp_path, monkeypatch):
    user_id, session_id = uuid4(), uuid4()
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id, user_id=user_id)
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    session = ChatSession(id=session_id, user_id=user_id, title="Readback")
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible", pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="test")

    async def wire(records):
        prepared = await ProviderService.prepare_request(
            provider=provider, model=model, tools=[], messages=ContextManager.project_fixture("System", records),
        )
        return _chat_body(prepared.request_for_transport())["messages"]

    def row(role, content, **fields):
        return Message(id=uuid4(), session_id=session_id, role=role, content=content,
                       created_at=datetime.now(UTC), attachments=[], **fields)

    records = [row("user", "Read"), row("assistant", "", tool_calls=[{
        "id": "source", "name": "read", "arguments": {},
    }]), row("tool", "x" * 4096, tool_call_id="source")]
    for call_id, name in (("page", "read"), ("nested", "session_tool_result_read")):
        result = records[-1]
        records.append(row("assistant", "", tool_calls=[{
            "id": call_id, "name": "session_tool_result_read", "arguments": {"message_id": str(result.id)},
        }]))
        records.append(row("tool", json.dumps(_tool_result_page(result, name, 0)), tool_call_id=call_id,
                           provider_data={"_matoloop": {"readbackPageCharacters": 256}}))
    before = await wire(records)
    for _ in range(2):
        db = _fork_db(session, records)
        session = await fork.fork_session(db, session.id, user_id)
        copied = [call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], Message)]
        records = [Message(**{col.key: deepcopy(getattr(item, col.key)) for col in Message.__table__.columns})
                   for item in copied]
    records.append(Message(id=uuid4(), session_id=session.id, role="user", content="Continue"))
    followup = await wire(records)
    pages = [json.loads(item["content"]) for item in followup if item.get("tool_call_id") in {"page", "nested"}]
    assert (json.dumps(followup[:-1]), [len(page["content"]) for page in pages]) == (json.dumps(before), [256, 256])


@pytest.mark.parametrize("finalized", [False, True])
async def test_fork_during_run_copies_only_completed_history_and_file_revisions(tmp_path, monkeypatch, finalized):
    user_id, session_id, run_id = uuid4(), uuid4(), uuid4()
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id, user_id=user_id)
    files = RootFileService(session_id, session_storage=storage, user_id=user_id)
    files.write_file("session", "note.txt", "completed")
    working = RootFileService(session_id, session_storage=storage, user_id=user_id, run_id=run_id)
    working.write_file("session", "note.txt", "unfinished", mode="replace", expected_sha256=files.working_revision("note.txt").sha256)
    other_id = uuid4()
    other = RootFileService(session_id, session_storage=storage, user_id=user_id, run_id=other_id)
    other.create_output_file("new.txt", b"x" * 4 * 1024 * 1024)
    if finalized:
        working.finalize_run(run_id)
        other.finalize_run(other_id)
    completed_id = uuid4()
    completed = RootFileService(session_id, session_storage=storage, user_id=user_id, run_id=completed_id)
    image = completed.create_output_file("image.png", b"Earlier image")
    completed.create_output_file("crossed.txt", b"Completed after the review started")
    revision = next(item for item in completed.finalize_run(completed_id) if item.file_id == image.file_id)
    messages = [Message(id=uuid4(), role=role, content=content, attachments=[], created_at=datetime.now(UTC))
                for role, content in [("user", "Earlier"), ("assistant", "Done"), ("user", "Create file"),
                                      ("assistant", ""), ("tool", "Image"),
                                      ("assistant", ""), ("user", "Continue"), ("tool", "Created"),
                                      ("assistant", "Finished"), ("user", "Review")]]
    messages[3].tool_calls = [{"id": "image", "name": "generate_image", "arguments": {}}]
    messages[4].tool_call_id = "image"
    messages[4].attachments = [MessageAttachment(
        id=uuid4(), kind="image", mime_type="image/png", file_root_id=session_id, file_id=revision.file_id,
        file_revision=revision.revision, file_path=revision.path, size_bytes=revision.size_bytes, sha256=revision.sha256,
    )]
    messages[5].tool_calls = [{"id": "create", "name": "write_file", "arguments": {}}]
    messages[7].tool_call_id = "create"
    for index in (3, 4, 5, 7, 8):
        messages[index].provider_data = {"_matoloop": {"runId": str(completed_id)}}
    db = _fork_db(ChatSession(id=session_id, user_id=user_id, title="Source"), messages, runs=[
        AgentRun(id=other_id, input_message_id=messages[-1].id, status="running"),
        AgentRun(id=run_id, input_message_id=messages[6].id, status="waiting_approval"),
    ])
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits(user_quota_mib=10)))

    target = await fork.fork_session(db, session_id, user_id)

    copied = [call.args[0].content for call in db.add.call_args_list if isinstance(call.args[0], Message)]
    attachment = next(call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], MessageAttachment))
    root = storage.session_path(target.id) / "files"
    assert (copied, (root / "note.txt").read_text(), sorted(path.name for path in root.glob("*.txt"))) == (
        ["Earlier", "Done", "Create file", "", "Image"], "completed", ["note.txt"],
    )
    assert AttachmentService(storage).read_source(attachment, target.id, current_only=True) == b"Earlier image"


async def test_fork_remaps_stored_resource_references(tmp_path, monkeypatch):
    user_id, session_id = uuid4(), uuid4()
    result_id, call_id = sorted(uuid4() for _ in range(2))
    arguments = {"message_token": f"mail:{result_id}:0"}
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id, user_id=user_id)
    messages = [
        Message(id=result_id, session_id=session_id, role="tool", attachments=[], created_at=datetime.now(UTC),
                content='{"messages":[{"messageToken":"encrypted-token"}]}',
                provider_data={"_matoloop": {"toolName": "mail_search"}}),
        Message(id=call_id, session_id=session_id, role="assistant", content="", attachments=[], created_at=datetime.now(UTC),
                tool_calls=[{"id": "read", "name": "mail_get_message", "arguments": arguments}],
                provider_data={"_matoloop": {"userEditedToolCalls": {"read": arguments}}, "responses_output_items": [{
                    "type": "function_call", "name": "mail_get_message", "arguments": json.dumps(arguments),
                }]}),
    ]
    db = _fork_db(ChatSession(id=session_id, user_id=user_id, title="Mail"), messages)
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))

    await fork.fork_session(db, session_id, user_id)

    copied = [call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], Message)]
    expected = {"message_token": f"mail:{copied[0].id}:0"}
    assert (
        copied[1].tool_calls[0]["arguments"],
        copied[1].provider_data["_matoloop"]["userEditedToolCalls"]["read"],
        "responses_output_items" in copied[1].provider_data,
    ) == (expected, expected, False)


@pytest.mark.parametrize("shared_companion", [False, True])
async def test_fork_imports_foreign_attachment_and_companion_without_sharing_storage(tmp_path, monkeypatch, shared_companion):
    storage = SessionStorage(tmp_path / "sessions")
    project_id, user_id = uuid4(), uuid4()
    source_id, foreign_id = uuid4(), uuid4()
    for session_id in (source_id, foreign_id):
        storage.provision(session_id, project_id, user_id=user_id)
    files = RootFileService(foreign_id, project_id=project_id, session_storage=storage)
    files.write_file("session", "report.pdf", "source")
    files.write_file("session", "report.txt", "extracted")
    source = files.working_revision("report.pdf")
    companion = files.working_revision("report.txt")
    revisions = [source]
    if shared_companion:
        files.write_file("session", "second.pdf", "other source")
        revisions.append(files.working_revision("second.pdf"))
    else:
        files.register_derived_file(source.file_id, companion.file_id, source_revision=source.revision, derived_revision=companion.revision)
    message = Message(id=uuid4(), session_id=source_id, role="tool", content="Done", created_at=datetime.now(UTC), attachments=[
        MessageAttachment(
            id=uuid4(), filename=revision.path, kind="document", processing_status="ready",
            file_root_id=foreign_id, file_id=revision.file_id, file_revision=revision.revision,
            file_path=revision.path, size_bytes=revision.size_bytes, sha256=revision.sha256,
            metadata_json=AttachmentService._companion_metadata(foreign_id, companion),
        ) for revision in revisions
    ], provider_data={"_matoloop": {"fileActions": [
        {"operation": "provide", "root": "session", "rootIdentity": str(foreign_id),
         "fileId": str(revision.file_id), "fileRevision": revision.revision,
         "path": revision.path, "filename": revision.path, "sizeBytes": revision.size_bytes}
        for revision in revisions
    ]}})
    db = _fork_db(ChatSession(id=source_id, user_id=user_id, project_id=project_id, title="Source"), [message])
    monkeypatch.setattr(fork, "SessionStorage", lambda: storage)
    monkeypatch.setattr(fork.SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    target = await fork.fork_session(db, source_id, user_id)
    stored = [call.args[0] for call in db.add.call_args_list]
    copied = [item for item in stored if isinstance(item, MessageAttachment)]
    copied_message = next(item for item in stored if isinstance(item, Message))
    storage.remove_session(foreign_id, project_id)
    contents = [AttachmentService(storage).read_derived_text(item, target.id) for item in copied]
    target_root = storage.session_path(target.id, project_id=project_id)
    RootFileService(target.id, project_id=project_id, session_storage=storage).delete_path("session", copied[0].file_path, recursive=False)
    assert (contents, [item["filename"] for item in message_payload(copied_message)["fileActions"]],
            (target_root / "files" / copied[0].metadata_json["companionFilePath"]).exists()) == (
        ["extracted"] * len(revisions), [item.path for item in revisions], shared_companion,
    )


def test_foreign_image_revisions_keep_only_the_current_image_visible(tmp_path):
    storage = SessionStorage(tmp_path / "sessions")
    project_id = uuid4()
    source_id, foreign_id, target_id = uuid4(), uuid4(), uuid4()
    for session_id in (source_id, foreign_id, target_id):
        storage.provision(session_id, project_id)
    files = RootFileService(foreign_id, project_id=project_id, session_storage=storage)
    files.write_file("session", "image.png", "old")
    old = files.working_revision("image.png")
    files.write_file("session", "image.png", "new", mode="replace", expected_sha256=old.sha256)
    service, imported = AttachmentService(storage), {}
    target = RootFileService(target_id, project_id=project_id, session_storage=storage)
    copied = [service.copy_attachment(MessageAttachment(
        id=uuid4(), kind="image", file_root_id=foreign_id, file_id=item.file_id, file_revision=item.revision,
        file_path=item.path, size_bytes=item.size_bytes, sha256=item.sha256,
    ), source_id, target, uuid4(), imported) for item in (old, files.working_revision("image.png"))]
    projected = latest_media_references([
        message_dict(Message(session_id=target_id, role="user", content="Image", attachments=[item])) for item in copied
    ])
    by_id = {str(item.id): item for item in copied}
    assert [service.read_source(by_id[item["id"]], target_id, current_only=True)
            for message in projected for item in message["attachments"]] == [b"new"]


@pytest.mark.parametrize(("state", "code"), [
    ("missing", "session.notFound"), ("child", "session.readOnly"),
    ("archived", "session.archived"),
])
async def test_fork_rejects_unavailable_sources_without_creating_data(state, code):
    user_id, session_id = uuid4(), uuid4()
    source = ChatSession(id=session_id, user_id=user_id,
                         parent_session_id=uuid4() if state == "child" else None,
                         archived_at=datetime.now(UTC) if state == "archived" else None)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [None if state == "missing" else source, False, False]
    with pytest.raises(SessionServiceError) as error:
        await fork.fork_session(db, session_id, user_id)
    assert (error.value.code, db.add.call_count) == (code, 0)


def test_historical_errors_remain_localizable_without_a_run():
    message = Message(id=uuid4(), role="assistant", content="", attachments=[], provider_data={
        "_matoloop": {"historicalError": {"code": "session.runAlreadyActive", "params": None}},
    })
    assert message_payload(message)["error"]["code"] == "session.runAlreadyActive"

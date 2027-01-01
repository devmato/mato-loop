import asyncio
import hashlib
import hmac
import json
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

import mato_loop_backend.agent.loop as mock_agent_loop
import mato_loop_backend.agent.runtime as mock_agent_runtime
import mato_loop_backend.agent.summarization as mock_agent_summarization
import mato_loop_backend.agent.titles as mock_agent_titles
import mato_loop_backend.execution.terminals as execution_terminals
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.api import workspace_service
from mato_loop_backend.api.errors import register_error_handlers
from mato_loop_backend.api.routes import approvals, projects, sessions, trash, vfs, workspace
from mato_loop_backend.automations import AutomationError, AutomationService
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.execution import ExecutionClientError
from mato_loop_backend.files import vfs as file_tree
from mato_loop_backend.files.service import FileRoot, RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import (
    AgentRun,
    Automation,
    AutomationRun,
    ChatSession,
    ExecutionAgent,
    LoginSession,
    Message,
    PermissionGrant,
    Project,
    QueuedAttachment,
    QueuedMessage,
    UserAccount,
    VoiceConnection,
    VoiceDelegation,
)
from mato_loop_backend.models.account import UserGroup
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions import cleanup
from mato_loop_backend.settings import SettingsStore, UserPreferences
from mato_loop_backend.settings.models import (
    PLAN_PROFILE_ID,
    AiSettings,
    LlmProviderConfig,
    ModelConfig,
)


@pytest.fixture
async def tree(request, tmp_path, monkeypatch):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    _mock_value = async_sessionmaker(engine, expire_on_commit=False)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    storage = SessionStorage(tmp_path / "sessions")
    monkeypatch.setattr(workspace_service, "RootFileService", lambda *args, **kwargs: RootFileService(
        *args, session_storage=storage, **kwargs
    ))
    for module in (sessions, projects, cleanup, file_tree):
        monkeypatch.setattr(module, "SessionStorage", lambda: storage)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            async with AsyncSession(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                user = UserAccount(username=f"subagent-{uuid4().hex}", password_hash="test")
                foreign = UserAccount(username=f"subagent-{uuid4().hex}", password_hash="test")
                user.group_id = foreign.group_id = str(uuid4())
                db.add(UserGroup(id=user.group_id, name=user.username, permissions={
                    "projects": True, "automations": True, "personalComputers": True, "profiles": None, "providers": None,
                }))
                await db.flush()
                db.add_all([user, foreign])
                await db.flush()
                parent = None
                records = []
                now = datetime.now(UTC)
                for index in range(3):
                    session = ChatSession(user_id=user.id, title=f"Session {index}", memory_mode="disabled")
                    if parent is not None:
                        session.parent_session_id = parent.id
                        session.spawned_by_run_id = records[-1][1].id
                        session.spawned_by_tool_call_id = "spawn"
                        session.spawn_index = 0
                    db.add(session)
                    await db.flush()
                    message = Message(session_id=session.id, role="user", content="Task", created_at=now)
                    db.add(message)
                    await db.flush()
                    run = AgentRun(session_id=session.id, status="completed", input_message_id=message.id)
                    db.add(run)
                    await db.flush()
                    answer = Message(session_id=session.id, role="assistant", content="Result", created_at=now + timedelta(seconds=1))
                    db.add(answer)
                    await db.flush()
                    run.result_message_id = answer.id
                    records.append((session, run, message))
                    parent = session
                    storage.provision(session.id)
                    RootFileService(session.id, session_storage=storage).write_file(FileRoot.SESSION, "note.txt", "original")
                await db.commit()
                yield SimpleNamespace(db=db, user=user, foreign=foreign, records=records, storage=storage)
        finally:
            await transaction.rollback()
    await engine.dispose()


async def test_get_usage_scopes_totals_context_and_shared_quota(tree, monkeypatch):
    from mato_loop_backend.models import Credential, ProviderQuotaRecord, TokenUsage
    from mato_loop_backend.permissions.policy import PermissionDecision
    from mato_loop_backend.tools import usage

    parent, child, other = (record[0] for record in tree.records)
    db = tree.db
    credential = Credential(id=uuid4(), kind="codex-oauth", label="Quota test", encrypted_payload=b"fixture")
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", credential_id=credential.id)
    model = ModelConfig(provider_id=provider.id, model_id="test")
    monkeypatch.setattr(usage, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    db.add(credential)
    await db.flush()
    db.add(ProviderQuotaRecord(
        provider_id=provider.id, credential_id=credential.id, connection_revision="", observed_at=datetime.now(UTC),
        windows=[
            {"remaining_percent": 65, "window_seconds": 604800, "reset_at": None},
            {"remaining_percent": 0, "window_seconds": 18000, "reset_at": 1},
        ],
    ))
    db.add(Message(session_id=parent.id, role="assistant", provider_data={"_matoloop": {"performance": {
        "providerId": str(provider.id), "modelId": model.model_id, "inputBudgetTokens": 100, "estimatedInputTokens": 41,
    }}}))
    for session, owner, tokens in [
        (parent, tree.user, 20), (child, tree.user, 15), (other, tree.user, 80), (child, tree.foreign, 90),
    ]:
        db.add(TokenUsage(user_id=owner.id, session_id=session.id, provider_id=provider.id, provider_name=provider.name,
                          model_id=model.model_id, purpose="chat", status="completed", input_tokens=tokens, output_tokens=2))
    await db.flush()
    context = SimpleNamespace(db=db, session=parent, model_id=model.id, ask=AsyncMock(return_value=PermissionDecision.ALLOW))

    async def report(**arguments):
        return json.loads((await usage.GET_USAGE.handler(usage.GET_USAGE.validate_arguments(arguments), context)).content)

    result = await report()
    assert context.ask.await_args.args[0].capability == "session.read"
    assert result["session"] == {"inputTokens": 35, "outputTokens": 4, "modelCalls": 2, "missingUsage": 0}
    assert result["subagents"] == [{
        "sessionId": str(child.id), "inputTokens": 15, "outputTokens": 2, "modelCalls": 1, "missingUsage": 0,
    }]
    assert result["context"]["estimatedRemainingTokens"] == 59
    assert "quota" not in result
    result = await report(scope="account")
    assert result["period"] == "30" and result["account"]["inputTokens"] == 115
    assert not {"session", "context", "subagents", "quota"}.intersection(result)
    db.add(TokenUsage(user_id=tree.user.id, provider_id=provider.id, provider_name=provider.name,
                      model_id=model.model_id, purpose="memory", status="completed", input_tokens=100,
                      cached_input_tokens=75, output_tokens=5, created_at=datetime.now(UTC) - timedelta(days=10)))
    tree.user.is_admin = True
    await db.flush()
    result = await report()
    assert result["quota"]["windows"] == [{"remainingPercent": 65, "windowSeconds": 604800}]
    recent = await report(scope="account", period="7")
    assert recent["account"]["inputTokens"] == 115 and recent["quota"]["shared"] is True
    result = await report(scope="account", period="all")
    assert (result["account"]["inputTokens"], result["account"]["cacheHitPercentage"]) == (215, 75)
    assert {row["purpose"]: row["inputTokens"] for row in result["breakdown"]} == {"chat": 115, "memory": 100}


async def test_completed_compaction_survives_restart(tree, monkeypatch):
    from mato_loop_backend.agent.background_compaction import BackgroundCompactions, CompactionDraft
    from mato_loop_backend.agent.projection import SummaryResult

    factory = async_sessionmaker(tree.db.bind, join_transaction_mode="create_savepoint")
    monkeypatch.setattr("mato_loop_backend.agent.background_compaction.AsyncSessionFactory", factory)
    session, run, message = tree.records[0]
    scope = session.user_id, session.id
    draft = CompactionDraft(message.id, run.result_message_id, None, "prefix", set())
    registry = BackgroundCompactions()
    registry.start(scope, draft, AsyncMock(return_value=SummaryResult("Prepared", None)))
    await asyncio.wait((draft.task,))
    assert not registry.drafts and (await BackgroundCompactions().load(tree.db, scope)).result.content == "Prepared"


async def test_assistant_review_uses_bounded_visible_references_after_dismissal(tree):
    from mato_loop_backend.agent.session_context import assistant_review
    from mato_loop_backend.models import Notification
    from mato_loop_backend.notifications import NotificationService
    from mato_loop_backend.permissions.policy import PermissionDecision
    from mato_loop_backend.settings import TrustLevel

    db = tree.db
    target, run, prompt = tree.records[0]
    assistant = ChatSession(user_id=tree.user.id, title="Assistant")
    public = ChatSession(user_id=tree.user.id, title="Public", trust_level="public")
    db.add_all([assistant, public])
    await db.flush()
    target.trust_level = "private"
    prompt.provider_data = {"_matoloop": {"source": {"type": "sessionHandoff", "sessionId": str(assistant.id)}}}
    for session in (target, public, assistant):
        db.add(Notification(user_id=tree.user.id, session_id=session.id, kind="session.response",
                            deduplication_key=f"message:{run.result_message_id if session is target else uuid4()}",
                            title="Do not include", body="Do not include"))
    await db.flush()
    allow = AsyncMock(return_value=PermissionDecision.ALLOW)
    before = await assistant_review(db, assistant, TrustLevel.PUBLIC, allow)
    assert before.count(str(run.result_message_id)) == 1 and "Do not include" not in before
    assert str(assistant.id) not in before and str(public.id) in before
    await NotificationService.mark_session_read(db, tree.user.id, target.id, datetime.now(UTC))
    assert await assistant_review(db, assistant, TrustLevel.PRIVATE, allow) == before
    limited = AsyncMock(side_effect=[PermissionDecision.ALLOW, PermissionDecision.ASK])
    reference = await assistant_review(db, assistant, TrustLevel.PUBLIC, limited)
    assert str(public.id) in reference and str(target.id) not in reference
    assert limited.await_args.args[1].capability == "session.read_sensitive"
    assert not await assistant_review(db, assistant, TrustLevel.PRIVATE, AsyncMock(return_value=PermissionDecision.DENY))


async def test_adaptive_history_uses_only_completed_pairs_in_the_child_session(tree):
    from mato_loop_backend.agent.adaptive import _previous_turns

    session, _, first = tree.records[1]
    for i in range(7):
        when = first.created_at + timedelta(minutes=i + 1)
        ask = Message(session_id=session.id, role="user", content=f"Ask {i}", created_at=when)
        reply = Message(session_id=session.id, role="assistant", content=f"Reply {i}",
                        created_at=when + timedelta(seconds=1))
        tree.db.add_all([ask, reply])
        await tree.db.flush()
        tree.db.add(AgentRun(session_id=session.id, status="failed" if i == 6 else "completed",
                             input_message_id=ask.id, result_message_id=reply.id))
    current = Message(session_id=session.id, role="user", content="Go", created_at=when + timedelta(minutes=1))
    assert list(await _previous_turns(tree.db, current)) == [(f"Ask {i}", f"Reply {i}") for i in range(5, 0, -1)]


async def test_adaptive_history_keeps_forked_turns_and_their_own_corrections(tree, monkeypatch):
    from mato_loop_backend.agent.adaptive import _previous_turns
    from mato_loop_backend.sessions import fork

    monkeypatch.setattr(fork, "SessionStorage", lambda: tree.storage)
    session, run, first = tree.records[0]
    first.provider_data = {"_matoloop": {"requestId": str(run.id)}}
    reply = await tree.db.get(Message, run.result_message_id)
    reply.provider_data = {"_matoloop": {"runId": str(run.id)}}
    other = str(uuid4())

    def add(role, text, ms, **host):
        tree.db.add(Message(session_id=session.id, role=role, content=text, provider_data={"_matoloop": host},
                            created_at=first.created_at + timedelta(milliseconds=ms)))

    add("user", "Parallel", 100, requestId=other)
    add("assistant", "Working", 200, runId=other, continuationSegment=True)
    add("user", "Only the title", 300, continuationRunId=str(run.id))
    add("user", "Not this task", 400, continuationRunId=other)
    add("assistant", "Other result", 500, runId=other)
    add("assistant", "Error", 600, runId=other, historicalError={"code": "agent.failed"})
    await tree.db.flush()
    copy = await fork.fork_session(tree.db, session.id, tree.user.id)
    current = Message(session_id=copy.id, role="user", content="Go", created_at=first.created_at + timedelta(minutes=1))
    assert list(await _previous_turns(tree.db, current)) == [
        ("Task\n\nOnly the title", "Result"), ("Parallel\n\nNot this task", "Other result"),
    ]


async def test_preloaded_text_message_can_pass_voice_transcription(tree):
    _, run, message = tree.records[0]
    await AgentRuntime._transcribe_voice_messages(tree.db, run)
    assert message.attachments == []


async def test_message_queue_persists_deduplicates_and_dispatches_fifo_with_uploads(tree, client, monkeypatch):
    from mato_loop_backend.sessions import message_queue

    db = tree.db
    session, _, _ = tree.records[0]
    schedule = Mock()
    monkeypatch.setattr(message_queue, "schedule_delivery", schedule)
    request_id, second_id = uuid4(), uuid4()
    response = await client.post(f"/api/sessions/{session.id}/messages/with-attachments", data={"payload": json.dumps({
        "content": "First", "run_id": str(request_id), "enqueue": True,
        "agent_profile_id": str(PLAN_PROFILE_ID),
    })}, files=[("attachments", ("note.txt", b"saved upload", "text/plain"))])
    response.raise_for_status()
    followup = await client.post(f"/api/sessions/{session.id}/messages", json={
        "content": "Second", "run_id": str(second_id), "enqueue": True, "after_run_id": str(request_id),
    })
    followup.raise_for_status()
    duplicate = await client.post(f"/api/sessions/{session.id}/messages", json={"content": "First", "run_id": str(request_id), "enqueue": True})
    duplicate.raise_for_status()
    assert schedule.call_args_list == [call(session.id), call(session.id)]
    listing = (await client.get("/api/sessions/message-queue")).json()["items"]
    assert [item["id"] for item in listing] == [str(request_id), str(second_id)]
    assert await message_queue.list_entries(db, tree.foreign.id) == []
    download = await client.get(listing[0]["attachments"][0]["url"])
    assert download.content == b"saved upload"

    async def accept(db, session, content, **kwargs):
        # Admission consumes the locked queue entry in the same transaction as the run.
        await message_queue.consume_head(
            db, session, kwargs["queued_message"], kwargs["run_id"], content, kwargs["agent_profile_id_override"],
        )
        message = Message(session_id=session.id, role="user", content=content)
        db.add(message)
        await db.flush()
        db.add(AgentRun(id=kwargs["run_id"], session_id=session.id, status="completed", input_message_id=message.id))
        await db.commit()

    start = AsyncMock(side_effect=accept)
    monkeypatch.setattr(AgentRuntime, "start", start)
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", lambda: nullcontext(db))
    db.expunge_all()
    await message_queue.deliver_next(session.id)
    assert start.await_args.kwargs["agent_profile_id_override"] == PLAN_PROFILE_ID
    assert (start.await_args.args[2], start.await_args.kwargs["attachments"][0].data) == ("First", b"saved upload")
    assert await db.get(QueuedAttachment, (request_id, 0)) is None
    assert [item["id"] for item in await message_queue.list_entries(db, tree.user.id)] == [str(second_id)]
    admitted = await db.get(AgentRun, request_id)
    removed = await client.delete(f"/api/sessions/{session.id}/queue/{request_id}", params={"require_present": True})
    download = await client.get(listing[0]["attachments"][0]["url"])
    assert [(response.status_code, response.json()["error"]["params"]["messageId"]) for response in (removed, download)] == [
        (409, str(admitted.input_message_id)), (409, str(admitted.input_message_id)),
    ]
    missing = await client.delete(f"/api/sessions/{session.id}/queue/{uuid4()}", params={"require_present": True})
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "session.messageNotFound")


@pytest.mark.parametrize("blocker", [None, "workspace", "preflight", "active", "public_model", "private_model", "voice"])
async def test_shell_completion_waits_for_chat_and_uses_existing_queue(tree, monkeypatch, blocker):
    from mato_loop_backend.agent.shell_job_delivery import deliver_round
    from mato_loop_backend.execution import DirectoryResult, ExecutionClient, shell_jobs
    from mato_loop_backend.execution.manager import execution_agent_connections
    from mato_loop_backend.models import ShellJob
    from mato_loop_backend.sessions import message_queue

    db = tree.db
    session, origin, _ = tree.records[0]
    agent = ExecutionAgent(user_id=session.user_id, alias="Workstation")
    db.add(agent)
    await db.flush()
    session_id = session.id
    session.agent_profile_id = PLAN_PROFILE_ID
    session.preferred_execution_agent_id = agent.id
    session.current_directory = "/changed" if blocker == "workspace" else "/work"
    session.trust_level = "public" if blocker in {"active", "private_model"} else "private"
    origin.execution_agent_id = agent.id
    origin.execution_agent_revision = agent.revision
    origin.current_directory_snapshot = "/work"
    origin.trust_level = "private"
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: {
        "filesystem.resolve", "filesystem.read", "filesystem.glob", "filesystem.grep.extended",
    })
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(
        return_value=DirectoryResult(path=session.current_directory),
        side_effect=ExecutionClientError("file.pathNotFound") if blocker == "preflight" else None,
    ))
    job_count = {"workspace": 1, "preflight": 1, "active": 4}.get(blocker, 2)
    jobs = [dict(id=uuid4(), session_id=session.id, run_id=origin.id, tool_call_id=f"shell-{i}",
                 execution_agent_id=agent.id, command="printf ready", status="running",
                 started_at=datetime.now(UTC), output={}) for i in range(job_count)]
    for job in jobs:
        db.add_all([ShellJob(**job), Message(session_id=session.id, role="tool", tool_call_id=job["tool_call_id"],
                                            content="{}", trust_level="private", provider_data={"_matoloop": {
                                                "runId": str(origin.id), "toolName": "shell_run",
                                                "shellExecution": {"id": str(job["id"]), "currentDirectory": "/work"},
                                            }})])
    origin.status = "waiting_approval"
    await db.commit()
    monkeypatch.setattr(shell_jobs, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", lambda: nullcontext(db))
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", trust_level="private")
    model = ModelConfig(provider_id=provider.id, model_id="model",
                        trust_level="public" if blocker == "public_model" else None)
    if blocker in {"public_model", "private_model"}:
        session.model_config_id = model.id
        await db.commit()
    monkeypatch.setattr(mock_agent_runtime, "load_effective_ai", AsyncMock(return_value=AiSettings(
        providers=[provider], models=[model], default_model_id=model.id,
    )))
    schedule = Mock()
    monkeypatch.setattr(AgentRuntime, "_schedule_run", schedule)
    monkeypatch.setattr(message_queue, "schedule_delivery", Mock())

    async def finish(job):
        live = shell_jobs.LiveShellJob(ShellJob(**job), tree.user.id)
        live.detached.set()
        live.set_output({"stdout": "progress\n" * 1000 + "FAILED test_example", "stderr": ""})
        await live.finish("failed", 7)

    for job in jobs[:2]:
        await finish(job)
    entry_id = await db.scalar(select(QueuedMessage.id).where(QueuedMessage.session_id == session_id)
                               .order_by(QueuedMessage.position).limit(1))
    await message_queue.deliver_next(session.id)
    before = schedule.call_count
    if blocker == "active":
        from mato_loop_backend.agent import run_wait, wakeups
        from mato_loop_backend.events import run_events

        origin.status = "running"
        await db.commit()
        signal = await deliver_round(db, session, origin)
        monkeypatch.setattr(AgentRuntime, "_continuation_wakeups", {})
        try:
            await wakeups.schedule(origin.id, 60, "Check CI")
            async with asyncio.timeout(3):
                resumed, _ = await asyncio.gather(run_wait.wait_for_work(AgentRuntime, origin.id, signal), finish(jobs[2]))
            assert resumed and wakeups.pending(origin.id).remaining() > 0
        finally:
            await wakeups.clear(origin.id)
            run_events.discard(origin.id)
        await finish(jobs[3])
        await deliver_round(db, session, origin)
        await deliver_round(db, session, origin)
        anchors = (await db.scalars(select(Message).where(
            Message.session_id == session_id, Message.provider_data["_matoloop"].has_key("shellJobRoundUpdate"),
        ).order_by(Message.created_at, Message.id))).all()
        assert (schedule.call_count, [[item["id"] for item in msg.provider_data["_matoloop"]["shellJobResults"]]
                                      for msg in anchors]) == (
            0, [[str(job["id"]) for job in batch] for batch in (jobs[:2], jobs[2:])],
        )
        return
    origin.status = "completed"
    if blocker == "voice":
        db.add(VoiceConnection(session_id=session.id, user_id=session.user_id, provider_id=uuid4(), model_id=uuid4(),
                               status="active", lease_until=datetime.now(UTC) + timedelta(minutes=5)))
    await db.commit()
    await message_queue.deliver_next(session_id)
    await message_queue.deliver_next(session_id)
    if blocker in {"workspace", "preflight"}:
        assert (schedule.call_count, await db.get(AgentRun, entry_id), await db.get(QueuedMessage, entry_id)) == (0, None, None)
        return
    [call] = schedule.call_args_list
    if blocker == "voice":
        from mato_loop_backend.voice.admission import active_session_task

        assert (await active_session_task(db, session)).run_id == call.args[0].id
    if blocker == "public_model":
        assert (call.args[0].trust_level, (await db.get(ChatSession, session_id)).trust_level) == ("public", "private")
    if blocker == "private_model":
        assert (call.args[0].trust_level, (await db.get(ChatSession, session_id)).trust_level) == ("private", "public")
    anchor = await db.get(Message, call.args[0].input_message_id)
    host = anchor.provider_data["_matoloop"]
    assert (before, anchor.role, host["origin"], [
        (item["id"], item["exitCode"], item["output"]["stdout"].endswith("FAILED test_example"))
        for item in host["shellJobResults"]
    ]) == (0, "assistant", "host", [(str(job["id"]), 7, True) for job in jobs])


async def test_message_submission_lookup_only_returns_owned_root_messages(tree, client):
    session, run, message = tree.records[0]
    child, child_run, _ = tree.records[1]
    run.status = "queued"
    child_run.status = "queued"
    await tree.db.commit()

    found = await client.get(f"/api/sessions/message-submissions/{run.id}")
    hidden = await client.get(f"/api/sessions/message-submissions/{child_run.id}")
    foreign = await sessions.session_service.find_message_submission(tree.db, tree.foreign.id, run.id)
    assert (found.status_code, found.json(), hidden.status_code, foreign) == (
        200, {"sessionId": str(session.id), "messageId": str(message.id)}, 404, None,
    )
    assert child.parent_session_id == session.id


@pytest.mark.parametrize("blocker", ["workspace", "predecessor", "handoff_project"])
async def test_message_queue_pauses_unsafe_followups_without_losing_the_entry(tree, monkeypatch, blocker):
    from mato_loop_backend.sessions import message_queue

    db = tree.db
    session, predecessor, _ = tree.records[0]
    request_id = uuid4()
    payload = {"content": "/git-check" if blocker == "workspace" else "Follow up"}
    if blocker == "handoff_project":
        payload.update(_source="sessionHandoff", _handoff_target=message_queue.handoff_binding(session))
    await message_queue.enqueue(db, session, request_id, payload, after_run_id=None if blocker == "handoff_project" else predecessor.id)
    if blocker == "workspace":
        session.current_directory = "/changed"
    elif blocker == "predecessor":
        predecessor.status = "failed"
    else:
        project = Project(user_id=session.user_id, name="New destination")
        db.add(project)
        await db.flush()
        session.project_id = project.id
    await db.commit()
    start = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "start", start)
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", lambda: nullcontext(db))
    await message_queue.deliver_next(session.id)
    entry = await db.get(QueuedMessage, request_id)
    assert (entry.paused, entry.error_code, start.await_count) == (
        True, "session.queuePredecessorFailed" if blocker == "predecessor" else "session.queueContextChanged", 0,
    )


async def test_handoff_queue_rechecks_resolved_model_at_admission(tree, monkeypatch):
    from mato_loop_backend.sessions import message_queue, service
    from mato_loop_backend.sessions.trust import handoff_model_binding

    db = tree.db
    session, _, _ = tree.records[0]
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    approved = ModelConfig(provider_id=provider.id, model_id="approved")
    changed = ModelConfig(provider_id=provider.id, model_id="changed")
    ai = AiSettings(providers=[provider], models=[approved, changed], default_model_id=changed.id)
    monkeypatch.setattr(service, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(mock_agent_runtime, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", lambda: nullcontext(db))
    request_id = uuid4()
    await message_queue.enqueue(db, session, request_id, {
        "content": "Approved brief", "_source": "sessionHandoff",
        "_handoff_target": message_queue.handoff_binding(session),
        "_handoff_model": handoff_model_binding(approved, provider),
        "_handoff_source_id": str(uuid4()), "_handoff_private": False,
    })
    session_id = session.id
    voice = VoiceConnection(session_id=session_id, user_id=session.user_id, provider_id=uuid4(), model_id=uuid4(),
                            status="starting", lease_until=datetime.now(UTC) + timedelta(minutes=5))
    db.add(voice)
    await db.commit()
    await message_queue.deliver_next(session_id)
    assert not (await db.get(QueuedMessage, request_id)).paused
    # An active connection can observe ordinary queued work once startup finishes.
    voice.status = 'active'
    await db.commit()
    await message_queue.deliver_next(session_id)
    entry = await db.get(QueuedMessage, request_id)
    assert (entry.paused, entry.error_code) == (True, "session.queueContextChanged")


async def test_handoff_note_does_not_skip_first_run_directory_grant(tree, monkeypatch):
    from mato_loop_backend.sessions import service

    db = tree.db
    source, _, _ = tree.records[0]
    target = ChatSession(user_id=tree.user.id, title="Empty destination")
    db.add(target)
    await db.flush()
    await service.save_handoff_note(db, target, uuid4(), "For later", source.id, private=True)
    monkeypatch.setattr(service, "load_effective_ai", AsyncMock(return_value=AiSettings()))
    monkeypatch.setattr(service, "validate_execution_preferences", AsyncMock(return_value=("/workspace", "ask")))
    grant = AsyncMock()
    monkeypatch.setattr(service, "add_directory_grant", grant)
    monkeypatch.setattr(AgentRuntime, "start", AsyncMock())
    await service.start_message(db, target, "First real request", target.agent_profile_id)
    grant.assert_awaited_once()


async def test_database_spawn_constraints_and_message_relationships(tree):
    db, user = tree.db, tree.user
    parent, parent_run, _ = tree.records[0]
    child, _, _ = tree.records[1]
    self_id = uuid4()
    base = dict(user_id=user.id, parent_session_id=parent.id, spawned_by_run_id=parent_run.id,
                spawned_by_tool_call_id="spawn", spawn_index=1)
    for overrides in (
        {"spawn_index": None}, {"spawn_index": -1}, {"spawn_index": 0},
        {"parent_session_id": self_id, "id": self_id},
        {"user_id": tree.foreign.id}, {"spawned_by_run_id": uuid4()},
    ):
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(ChatSession(**(base | overrides)))
                await db.flush()
    loaded = await db.scalar(select(ChatSession).where(ChatSession.id == child.id).options(selectinload(ChatSession.messages)))
    assert len(loaded.messages) == 2
    assert all(message.session_id == child.id for message in loaded.messages)
    child_id = child.id
    await db.delete(parent)
    await db.flush()
    assert await db.scalar(select(ChatSession.id).where(ChatSession.id == child_id)) is None
    assert await db.scalar(select(AgentRun.id).where(AgentRun.session_id == child_id)) is None
    assert await db.scalar(select(Message.id).where(Message.session_id == child_id)) is None


@pytest.fixture
async def client(tree):
    app = FastAPI()
    for module in (sessions, workspace, vfs, approvals, projects, trash):
        app.include_router(module.router, prefix="/api")
    register_error_handlers(app)
    app.dependency_overrides[require_user] = lambda: tree.user

    async def db_override():
        yield tree.db

    app.dependency_overrides[get_db_session] = db_override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        yield client


async def test_first_text_submission_is_persisted_and_acknowledged_before_dispatch(tree, client, monkeypatch):
    from mato_loop_backend.sessions import templates

    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test-model")
    ai = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    monkeypatch.setattr(templates, "load_effective_ai", AsyncMock(return_value=ai))
    dispatch = []
    request_id = uuid4()
    acknowledged = None
    commit = AsyncMock(wraps=tree.db.commit)
    monkeypatch.setattr(tree.db, "commit", commit)

    async def execute(run_id):
        dispatch.append((run_id, commit.await_count, acknowledged))

    monkeypatch.setattr(AgentRuntime, "_run", execute)
    monkeypatch.setattr(AgentRuntime, "_generate_title", AsyncMock())
    app = client._transport.app

    async def observe_acknowledgement(scope, receive, send):
        async def send_and_record(event):
            nonlocal acknowledged
            await send(event)
            if event["type"] == "http.response.body" and not event.get("more_body"):
                acknowledged = json.loads(event["body"])["message"]["id"]

        await app(scope, receive, send_and_record)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(observe_acknowledgement), base_url="http://test") as http:
        response = await http.post("/api/sessions", json={"content": "First message", "run_id": str(request_id)})
    response.raise_for_status()
    await asyncio.sleep(0)
    assert dispatch == [(request_id, 1, str((await tree.db.get(AgentRun, request_id)).input_message_id))]


async def test_http_repeat_retry_preserves_failed_runs_and_original_input(tree, client, monkeypatch):
    from mato_loop_backend.agent.context import ContextManager

    db = tree.db
    parent, run, message = tree.records[0]
    session_id, message_id = parent.id, message.id
    original_message = (message_id, message.role, message.content, message.created_at)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="model", name="Renamed model")
    settings = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    parent.model_config_id = uuid4()
    run.model_config_id = model.id
    run.model_name = "Original model"
    run.trust_level = "private"
    run.pseudonymization_enabled = False
    schedule = Mock()
    monkeypatch.setattr(AgentRuntime, "_schedule_run", schedule)
    _mock_value = AsyncMock(return_value=settings)
    for _mock_target in (mock_agent_runtime, mock_agent_loop, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'load_effective_ai', _mock_value)
    step = await db.get(Message, run.result_message_id)
    step.created_at = datetime.now(UTC)
    step.provider_data = {"_matoloop": {"runId": str(run.id)}}
    step.tool_calls = [{"id": "check", "name": "read", "arguments": {}},
                       {"id": "write", "name": "write_file", "arguments": {}}]
    db.add(Message(session_id=session_id, role="tool", tool_call_id="check", content='{"checked":true}',
                   provider_data=step.provider_data, created_at=datetime.now(UTC)))
    await db.flush()
    await AgentRuntime._terminalize_incomplete_tool_calls(db, session_id, run_id=run.id)
    correction = Message(session_id=session_id, role="user", content="Check the result first", created_at=datetime.now(UTC),
                         provider_data={"_matoloop": {"continuationRunId": str(run.id)}})
    db.add(correction)
    run_ids = [run.id]
    failures = {}

    for attempt, error_code in enumerate(("agent.backendRestarted", None, "provider.requestFailed"), start=1):
        run.status = "failed" if error_code else "cancelled"
        run.error = error_code
        run.completed_at = datetime.now(UTC) + timedelta(seconds=attempt + 1)
        error = Message(
            session_id=session_id, role="assistant", content="", error_code=error_code,
            error_run_id=run.id if error_code else None, created_at=run.completed_at,
            generation_status="completed" if error_code else "interrupted",
            provider_data={"_matoloop": {"runId": str(run.id)}},
        )
        db.add(error)
        await db.flush()
        run.result_message_id = error.id
        if error_code:
            failures[run.id] = error_code
        error_id = error.id
        await db.commit()
        await db.refresh(tree.user)

        response = await client.post(f"/api/sessions/{session_id}/messages/{error_id}/retry")

        assert response.status_code == 202, response.text
        assert response.json()["modelName"] == "Original model"
        retry_id = UUID(response.json()["runId"])
        assert retry_id not in run_ids
        run_ids.append(retry_id)
        runs = list((await db.scalars(
            select(AgentRun).where(AgentRun.session_id == session_id)
            .execution_options(populate_existing=True)
        )).all())
        assert {item.id for item in runs} == set(run_ids)
        assert all(item.input_message_id == message_id for item in runs)
        assert all((item.model_config_id, item.model_name) == (model.id, "Original model") for item in runs)
        assert {item.id: (item.trust_level, item.pseudonymization_enabled) for item in runs} == {
            run_ids[0]: ("private", False),
            **{key: (provider.trust_level.value, provider.pseudonymization_enabled) for key in run_ids[1:]},
        }
        assert {item.id: item.error for item in runs if item.status == "failed"} == failures
        assert all(item.result_message_id is None for item in runs)
        run = next(item for item in runs if item.id == retry_id)
        records = await AgentRuntime._records(db, session_id, for_context=True)
        assert (records[0].id, records[0].role, records[0].content, records[0].created_at) == original_message
        history, _ = await ContextManager.turn_history(db, parent, run, records, delegated=False)
        assert history.current_user.id == correction.id
        projected = ContextManager.project_fixture("System", history.ordered)
        tools = {row["tool_call_id"]: row["content"] for row in projected if row["role"] == "tool"}
        assert json.loads(tools["check"]) == {"checked": True} and "tool.executionInterrupted" in tools["write"]
        assert run.status == "queued" and run.error is None
        assert schedule.call_count == attempt
        assert schedule.call_args.args == (run,)


async def test_personal_folder_and_session_mounts_keep_distinct_lifecycles(tree, client):
    owner, child = (str(row[0].id) for row in tree.records[:2])
    settings = (await client.get('/api/vfs/settings')).raise_for_status().json()
    params = {'scope': 'vfs', 'root_identity': settings['binding']}
    directory = '/work_100%'
    created = await client.post('/api/workspace/directories', params=params, json={
        'parent': '/', 'name': directory[1:],
    })
    assert created.raise_for_status().json()['path'] == directory
    choice = {'binding': settings['binding'], 'sessionId': owner, 'path': directory}
    (await client.put('/api/vfs/directory', json=choice)).raise_for_status()
    blocked = await client.put('/api/vfs/directory', json={**choice, 'sessionId': child})
    assert blocked.status_code == 403 and blocked.json()['error']['code'] == 'session.readOnly'
    original = f'/Sessions/{owner}/note.txt'
    paths = {'path': original, 'destination': directory + '/note.txt', 'destination_scope': 'vfs'}
    move = await client.post('/api/workspace/entries/move', params=params, json=paths)
    assert move.json()['error']['code'] == 'file.crossBoundaryMoveUnavailable'
    (await client.post('/api/workspace/entries/copy', params=params, json=paths)).raise_for_status()
    (await client.post('/api/workspace/entries/move', params=params, json={
        'path': directory, 'destination': '/final', 'destination_scope': 'vfs',
    })).raise_for_status()
    tree.db.expire_all()
    await tree.db.refresh(tree.user)
    folder = await client.get('/api/vfs/directory', params={'sessionId': owner})
    assert folder.raise_for_status().json()['path'] == '/final'
    copy = await client.get('/api/workspace/files/download', params={**params, 'path': '/final/note.txt'})
    assert copy.content == b'original'
    blocked = await client.delete('/api/workspace/entries', params={**params, 'path': original})
    assert blocked.json()['error']['code'] == 'file.rootMutationForbidden'
    assert (tree.storage.session_path(UUID(owner)) / 'files' / 'note.txt').read_bytes() == b'original'


async def test_personal_workspace_edits_require_live_revision_without_session(client):
    settings = (await client.get('/api/vfs/settings')).raise_for_status().json()
    params = {'scope': 'vfs', 'root_identity': settings['binding']}
    created = await client.post('/api/workspace/files', params={**params, 'parent': '/'},
                                files={'file': ('draft.txt', b'')})
    path = created.raise_for_status().json()['entry']['path']
    preview = await client.get('/api/workspace/files/preview', params={**params, 'path': path})
    edit = {'path': path, 'content': 'edited', 'expected_revision': preview.json()['revision']}
    updated = await client.put('/api/workspace/files', params=params, json=edit)
    assert updated.raise_for_status().json()['revision'] == hashlib.sha256(b'edited').hexdigest()
    stale = await client.put('/api/workspace/files', params=params, json={**edit, 'content': 'stale'})
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'file.changed'
    renamed = await client.patch('/api/workspace/entries', params=params, json={'path': path, 'name': 'done.txt'})
    assert renamed.raise_for_status().json()['entry']['path'] == '/done.txt'
    listing = (await client.get('/api/workspace/entries', params={**params, 'path': '/'})).json()
    assert listing['hasMore'] is False and listing['nextOffset'] is None
    assert {item['path'] for item in listing['entries'] if item['system']} == {'/Sessions', '/Projekte'}
    deleted = await client.delete('/api/workspace/entries', params={**params, 'path': '/done.txt'})
    assert deleted.status_code == 204


async def test_child_http_mutations_block_real_storage_and_grants(tree, client):
    child, run, message = tree.records[1]
    child_id = child.id
    grant = PermissionGrant(session_id=child_id, capability="file.write", resource_type="root_path", resource_scope="test")
    tree.db.add(grant)
    await tree.db.commit()
    grant_id = grant.id
    query = f"?scope=session&session_id={child_id}"
    mutations = [
        ("POST", "/api/workspace/directories" + query, {"parent": ".", "name": "new"}),
        ("PUT", "/api/workspace/files" + query, {"path": "note.txt", "content": "changed", "expected_revision": "a" * 64}),
        ("PATCH", "/api/workspace/entries" + query, {"path": "note.txt", "name": "renamed.txt"}),
        ("DELETE", "/api/workspace/entries" + query + "&path=note.txt", None),
        ("POST", "/api/workspace/files/openscad/render" + query, {"path": "note.scad"}),
        ("POST", "/api/workspace/files/revisions/1/activate" + query, {"path": "note.txt", "fileId": str(uuid4()), "expectedCurrentRevision": 1}),
        ("POST", "/api/workspace/entries/move" + query, {"path": "note.txt", "destination": "moved.txt", "destination_scope": "session"}),
        ("POST", "/api/workspace/entries/copy" + query, {"path": "note.txt", "destination": "copy.txt", "destination_scope": "session"}),
        ("POST", f"/api/sessions/{child_id}/messages", {"content": "manual"}),
        ("PATCH", f"/api/sessions/{child_id}", {"title": "changed"}),
        ("DELETE", f"/api/sessions/{child_id}", None),
        ("POST", f"/api/sessions/{child_id}/runs/{run.id}/cancel", None),
        ("POST", f"/api/sessions/{child_id}/messages/{message.id}/undo", None),
        ("POST", f"/api/sessions/{child_id}/messages/{message.id}/retry", None),
        ("DELETE", f"/api/approvals/sessions/{child_id}/permissions", None),
        ("DELETE", f"/api/approvals/sessions/{child_id}/permissions/{grant_id}", None),
    ]
    for method, url, payload in mutations:
        response = await client.request(method, url, json=payload)
        assert (response.status_code, response.json()["error"]["code"]) == (403, "session.readOnly"), (url, response.text)
    response = await client.post("/api/workspace/files" + query, files={"file": ("upload.txt", b"upload")})
    assert response.status_code == 403 and response.json()["error"]["code"] == "session.readOnly"
    response = await client.post(
        f"/api/workspace/directories?scope=filesystem&session_id={child_id}&execution_agent_id={uuid4()}",
        json={"parent": "/", "name": "blocked"},
    )
    assert response.status_code == 403 and response.json()["error"]["code"] == "session.readOnly"
    files = RootFileService(child_id, session_storage=tree.storage)
    assert files.read_bytes(FileRoot.SESSION, "note.txt", limit=100) == b"original"
    assert await tree.db.get(PermissionGrant, grant_id) is not None
    assert [entry.name for entry in files.list_entries(FileRoot.SESSION, ".").entries] == ["note.txt"]


async def test_child_reads_exports_and_copy_out_remain_available(tree, client):
    parent_id, child_id = tree.records[0][0].id, tree.records[1][0].id
    response = await client.get(f"/api/sessions/{parent_id}/children")
    assert response.status_code == 200 and response.json()[0]["id"] == str(child_id)
    response = await client.get(f"/api/workspace/files/download?scope=session&session_id={child_id}&path=note.txt")
    assert response.status_code == 200 and response.content == b"original"
    response = await client.post(f"/api/workspace/entries/copy?scope=session&session_id={child_id}", json={
        "path": "note.txt", "destination": "export.txt", "destination_scope": "session", "destination_session_id": str(parent_id),
    })
    assert response.status_code == 200, response.text
    assert RootFileService(parent_id, session_storage=tree.storage).read_bytes(FileRoot.SESSION, "export.txt", limit=100) == b"original"
    response = await client.post(f"/api/workspace/directories?scope=session&session_id={parent_id}", json={"parent": ".", "name": "allowed"})
    assert response.status_code == 201
    tree.user = tree.foreign
    response = await client.get(f"/api/workspace/files/download?scope=session&session_id={child_id}&path=note.txt")
    assert response.status_code == 404
    response = await client.post(f"/api/workspace/directories?scope=session&session_id={child_id}", json={"parent": ".", "name": "hidden"})
    assert response.status_code == 404


@pytest.mark.parametrize("in_project", [False, True])
async def test_session_delete_with_persistent_user_after_rollback(tree, client, in_project):
    db, storage = tree.db, tree.storage
    parent = tree.records[0][0]
    ids = [item[0].id for item in tree.records]
    project_id = None
    if in_project:
        project = Project(user_id=tree.user.id, name="Preserved project")
        db.add(project)
        await db.flush()
        project_id = parent.project_id = project.id
        storage.remove_session(parent.id)
        storage.provision(parent.id, project_id)
        survivor = ChatSession(user_id=tree.user.id, project_id=project_id, title="Preserved session")
        db.add(survivor)
        await db.flush()
        survivor_id = survivor.id
        storage.provision(survivor_id, project_id)
        RootFileService(survivor_id, project_id=project_id, session_storage=storage).write_file(
            FileRoot.SESSION, "retained.txt", "preserve"
        )
        await db.commit()

    response = await client.delete(f"/api/sessions/{ids[0]}")

    assert response.status_code == 204, response.text
    assert not (await db.scalars(select(ChatSession.id).where(ChatSession.id.in_(ids)))).all()
    assert not storage.session_path(ids[0], project_id=project_id).exists()
    assert all(not storage.session_path(item_id).exists() for item_id in ids[1:])
    assert list(storage.trash_dir.iterdir()) == []
    if in_project:
        assert await db.get(Project, project_id) is not None
        assert await db.get(ChatSession, survivor_id) is not None
        assert (storage.logical_root_path(survivor_id, project_id) / "files" / "retained.txt").read_text() == "preserve"


async def test_project_delete_cleans_cross_project_descendants_and_preserves_other_project(tree):
    db, storage = tree.db, tree.storage
    user_id = tree.user.id
    parent, child, grandchild = [item[0] for item in tree.records]
    ids = [parent.id, child.id, grandchild.id]
    project = Project(user_id=user_id, name="Parent project")
    other = Project(user_id=user_id, name="Child snapshot project")
    db.add_all([project, other])
    await db.flush()
    parent.project_id = child.project_id = project.id
    await db.flush()
    assert await projects._session_count(db, project) == 1
    child.project_id = other.id
    survivor = ChatSession(user_id=user_id, project_id=other.id, title="Preserved session")
    db.add(survivor)
    await db.flush()
    survivor_id = survivor.id
    for session in (parent, child, survivor):
        storage.remove_session(session.id)
        storage.provision(session.id, session.project_id)
    other_project_id = other.id
    other_root = storage.logical_root_path(survivor_id, other.id)
    RootFileService(survivor_id, project_id=other.id, session_storage=storage).write_file(FileRoot.SESSION, "retained.txt", "preserve")
    await db.commit()
    impact = await projects.project_delete_impact(project.id, tree.user, db)
    assert impact["sessionCount"] == 1
    await projects.delete_project(project.id, tree.user, db, automation_impact=impact["automationImpact"])
    assert not (await db.scalars(select(ChatSession.id).where(ChatSession.id.in_(ids)))).all()
    assert await db.get(Project, other_project_id) is not None
    assert await db.get(ChatSession, survivor_id) is not None
    assert (other_root / "files" / "retained.txt").read_text() == "preserve"
    assert not storage.session_path(ids[0], project_id=project.id).exists()
    assert not storage.session_path(ids[1], project_id=other_project_id).exists()
    assert not storage.session_path(ids[2]).exists()
    assert list(storage.trash_dir.iterdir()) == []


async def test_first_message_undo_keeps_parent_and_storage_but_deletes_children(tree):
    parent, _, message = tree.records[0]
    ids = [item[0].id for item in tree.records]
    response = await sessions.undo_user_message(parent.id, message.id, tree.user, tree.db)
    assert response["draft"]["content"] == message.content
    assert (await tree.db.scalars(select(ChatSession.id).where(ChatSession.id.in_(ids)))).all() == [parent.id]
    assert tree.storage.session_path(parent.id).exists()
    assert all(not tree.storage.session_path(item_id).exists() for item_id in ids[1:])


async def test_suffix_undo_preserves_earlier_children_and_removes_child_run_cycle(tree):
    db, storage = tree.db, tree.storage
    parent, _, initial = tree.records[0]
    parent_id = parent.id
    retained_ids = [item[0].id for item in tree.records]
    request = Message(session_id=parent_id, role="user", content="Remove this turn", created_at=initial.created_at + timedelta(seconds=2))
    db.add(request)
    await db.flush()
    run = AgentRun(session_id=parent_id, input_message_id=request.id, status="completed")
    db.add(run)
    await db.flush()
    child = ChatSession(user_id=tree.user.id, parent_session_id=parent_id,
                        spawned_by_run_id=run.id, spawned_by_tool_call_id="suffix", spawn_index=0)
    db.add(child)
    await db.flush()
    child_input = Message(session_id=child.id, role="user", content="Child task")
    db.add(child_input)
    await db.flush()
    child_run = AgentRun(session_id=child.id, input_message_id=child_input.id, status="failed")
    db.add(child_run)
    await db.flush()
    error = Message(session_id=child.id, role="assistant", content="", error_code="provider.requestFailed", error_run_id=child_run.id)
    db.add(error)
    await db.flush()
    child_run.result_message_id = error.id
    child_id, run_id, child_run_id, request_id = child.id, run.id, child_run.id, request.id
    storage.provision(child_id)
    await db.commit()
    result = await sessions.undo_user_message(parent_id, request_id, tree.user, db)
    assert result["draft"]["content"] == "Remove this turn"
    assert set((await db.scalars(select(ChatSession.id).where(ChatSession.id.in_(retained_ids)))).all()) == set(retained_ids)
    assert await db.scalar(select(ChatSession.id).where(ChatSession.id == child_id)) is None
    assert await db.scalar(select(AgentRun.id).where(AgentRun.id == child_run_id)) is None
    assert await db.scalar(select(AgentRun.input_message_id).where(AgentRun.id == run_id)) is None
    assert not storage.session_path(child_id).exists()
    assert all(storage.session_path(item_id).exists() for item_id in retained_ids)


@pytest.mark.parametrize("retry", [False, True], ids=["undo", "retry"])
async def test_only_undo_trims_reused_child_history(tree, monkeypatch, retry):
    db = tree.db
    parent, _, initial = tree.records[0]
    child = tree.records[1][0]
    child_id = child.id
    request = Message(session_id=parent.id, role="user", content="Follow up", created_at=initial.created_at + timedelta(seconds=2))
    db.add(request)
    await db.flush()
    run = AgentRun(session_id=parent.id, input_message_id=request.id, status="failed")
    db.add(run)
    await db.flush()
    instruction = Message(session_id=child.id, role="user", content="Discard this instruction",
                          created_at=request.created_at, provider_data={"_matoloop": {"delegationSource": {
                              "sessionId": str(parent.id), "runId": str(run.id),
                          }}})
    error = Message(session_id=parent.id, role="assistant", content="", error_code="provider.requestFailed", error_run_id=run.id,
                    created_at=request.created_at + timedelta(seconds=1))
    db.add_all([instruction, error])
    await db.flush()
    child_run = AgentRun(session_id=child.id, input_message_id=instruction.id, status="completed")
    db.add(child_run)
    db.add(Message(session_id=child.id, role="assistant", content="Discard this result", created_at=error.created_at))
    await db.commit()
    if retry:
        monkeypatch.setattr(AgentRuntime, "retry", AsyncMock(return_value=run))
        await sessions.retry_failed_message(parent.id, error.id, tree.user, db)
    else:
        await sessions.undo_user_message(parent.id, request.id, tree.user, db)
    expected = ["Task", "Result"] + (["Discard this instruction", "Discard this result"] if retry else [])
    assert (await db.scalars(select(Message.content).where(Message.session_id == child_id)
                             .order_by(Message.created_at, Message.id))).all() == expected


async def test_automation_and_terminal_attach_reject_real_child(tree, monkeypatch):
    child = tree.records[1][0]
    with pytest.raises(AutomationError, match="session.readOnly"):
        await AutomationService.normal_session(tree.db, child.id, tree.user.id, field="sessionId")

    @asynccontextmanager
    async def database():
        yield tree.db

    monkeypatch.setattr(execution_terminals, "AsyncSessionFactory", database)
    login = LoginSession(
        user_id=tree.user.id, token_hash=uuid4().hex,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    tree.db.add(login)
    await tree.db.flush()
    with pytest.raises(ExecutionClientError, match="session.notFound"):
        await execution_terminals.validate_terminal_access(tree.user.id, child.id, uuid4(), login.id)


async def test_multiple_automations_share_session_and_deletion_preserves_its_tree(tree):
    parent = tree.records[0][0]
    ids = [item[0].id for item in tree.records]
    automation, other = [await AutomationService.create(
        tree.db, user_id=tree.user.id, session_id=parent.id, name=name,
        task="Task", enabled=True, schedules=[],
    ) for name in ("Daily report", "Weekly report")]
    await tree.db.commit()
    await AutomationService.delete(tree.db, automation.id, tree.user.id, expected_revision=automation.revision)
    assert set((await tree.db.scalars(select(ChatSession.id).where(ChatSession.id.in_(ids)))).all()) == set(ids)
    assert await tree.db.scalar(select(Automation.id).where(Automation.execution_session_id == parent.id)) == other.id
    assert all(tree.storage.session_path(item_id).exists() for item_id in ids)
    assert list(tree.storage.trash_dir.iterdir()) == []


async def test_archive_restoration_keeps_individual_session_state_and_drops_queued_work(tree):
    from datetime import UTC, datetime, timedelta

    from mato_loop_backend.sessions.archive import is_session_archived, set_archived

    db = tree.db
    session = tree.records[0][0]
    project = Project(user_id=tree.user.id, name="Archive test")
    db.add(project)
    await db.flush()
    session.project_id = project.id
    past = datetime.now(UTC) - timedelta(days=1)
    automation = await AutomationService.create(db, user_id=tree.user.id, session_id=session.id,
        name="Report", task="Report", enabled=True, schedules=[{"run_at": past, "enabled": True}], now=past - timedelta(seconds=1))
    queued = await AutomationService.enqueue_manual(db, automation.id, tree.user.id)
    await set_archived(db, session, True)
    await set_archived(db, project, True)
    assert session.updated_at is not None and project.updated_at is not None
    await set_archived(db, project, False)
    assert await is_session_archived(db, session)
    await db.refresh(queued)
    assert queued.status == "cancelled"
    await set_archived(db, session, False)
    assert not await is_session_archived(db, session)
    assert automation.enabled and session.project_id == project.id
    assert await AutomationService.enqueue_due(db) == 0


@pytest.fixture
async def trash_tree(tree, monkeypatch):
    await SettingsStore.save(tree.db, UserPreferences(trash_enabled=True, trash_retention_days=7), user_id=tree.user.id)
    await tree.db.commit()
    # All fixture runs are completed; cancellation otherwise opens an unrelated transaction.
    monkeypatch.setattr(AgentRuntime, "cancel_descendants", AsyncMock())
    return tree


async def test_trash_session_preserves_history_files_and_fixed_deadline(trash_tree, client):
    tree = trash_tree
    db = tree.db
    parent, child, _ = [row[0] for row in tree.records]
    ids = [row[0].id for row in tree.records]
    history = set(await db.execute(select(Message.id, Message.content).where(Message.session_id.in_(ids))))
    voice = VoiceConnection(session_id=child.id, user_id=tree.user.id, provider_id=uuid4(), model_id=uuid4(),
                            status="active", lease_until=datetime.now(UTC) + timedelta(minutes=5))
    db.add(voice)
    await db.commit()
    blocked = await client.delete(f"/api/sessions/{parent.id}")
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "voice.busy")
    await db.refresh(parent)
    assert parent.delete_at is None
    voice.status = "ended"
    await db.commit()
    before = datetime.now(UTC)
    response = await client.delete(f"/api/sessions/{parent.id}")
    assert response.status_code == 204, response.text
    await db.refresh(parent)
    deadline = parent.delete_at
    assert before + timedelta(days=7) <= deadline <= datetime.now(UTC) + timedelta(days=7)
    await SettingsStore.save(db, UserPreferences(trash_enabled=False, trash_retention_days=1), user_id=tree.user.id)
    await db.commit()
    listing = (await client.get("/api/trash")).json()
    assert [(item["id"], datetime.fromisoformat(item["deleteAt"])) for item in listing["sessions"]] == [(str(parent.id), deadline)]
    for session_id in ids:
        assert (await client.get(f"/api/sessions/{session_id}")).status_code == 404
        assert (tree.storage.logical_root_path(session_id, None) / "files" / "note.txt").read_text() == "original"
    assert set(await db.execute(select(Message.id, Message.content).where(Message.session_id.in_(ids)))) == history
    assert set(await db.scalars(select(AgentRun.id).where(AgentRun.session_id.in_(ids)))) == {row[1].id for row in tree.records}
    assert (await client.post(f"/api/trash/sessions/{parent.id}/restore")).status_code == 204
    assert (await client.get(f"/api/sessions/{child.id}")).status_code == 200


async def test_trash_project_restore_preserves_archive_and_individual_trash(trash_tree, client):
    tree = trash_tree
    db = tree.db
    parent = tree.records[0][0]
    archived_at = datetime.now(UTC) - timedelta(days=1)
    project = Project(user_id=tree.user.id, name="Recoverable project", archived_at=archived_at)
    db.add(project)
    await db.flush()
    parent.project_id = project.id
    parent.archived_at = archived_at
    independent = ChatSession(user_id=tree.user.id, project_id=project.id, title="Individually deleted")
    db.add(independent)
    await db.commit()
    assert (await client.delete(f"/api/sessions/{independent.id}")).status_code == 204
    deadline = independent.delete_at
    assert (await client.delete(f"/api/projects/{project.id}")).status_code == 204
    listing = (await client.get("/api/trash")).json()
    assert [item["id"] for item in listing["projects"]] == [str(project.id)]
    assert listing["sessions"] == []
    contents = (await client.get(f"/api/trash/projects/{project.id}/sessions")).json()["items"]
    assert {item["id"] for item in contents} == {str(parent.id), str(independent.id)}
    blocked = await client.post(f"/api/trash/sessions/{independent.id}/restore")
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "trash.parentDeleted")
    assert (await client.post(f"/api/trash/projects/{project.id}/restore")).status_code == 204
    await db.refresh(project)
    await db.refresh(parent)
    await db.refresh(independent)
    assert (project.delete_at, project.archived_at, parent.archived_at, independent.delete_at) == (
        None, archived_at, archived_at, deadline,
    )
    assert [item["id"] for item in (await client.get("/api/trash")).json()["sessions"]] == [str(independent.id)]


async def test_trash_restore_rejects_expired_and_foreign_entries(trash_tree, client):
    tree = trash_tree
    session = tree.records[0][0]
    session.delete_at = datetime.now(UTC) - timedelta(seconds=1)
    deadline = session.delete_at
    foreign = Project(user_id=tree.foreign.id, name="Private trash", delete_at=datetime.now(UTC) + timedelta(days=1))
    foreign_session = ChatSession(user_id=tree.foreign.id, title="Private session", delete_at=foreign.delete_at)
    tree.db.add_all([foreign, foreign_session])
    await tree.db.commit()
    assert (await client.get(f"/api/trash/projects/{foreign.id}/sessions")).status_code == 404
    expired = await client.post(f"/api/trash/sessions/{session.id}/restore")
    assert (expired.status_code, expired.json()["error"]["code"]) == (409, "trash.expired")
    for kind, item in (("projects", foreign), ("sessions", foreign_session)):
        response = await client.post(f"/api/trash/{kind}/{item.id}/restore")
        assert (response.status_code, response.json()["error"]["code"]) == (404, "trash.notFound")
    listing = (await client.get("/api/trash")).json()
    assert listing["projects"] == []
    assert [item["id"] for item in listing["sessions"]] == [str(session.id)]
    await tree.db.refresh(session)
    assert session.delete_at == deadline


async def test_trash_automatic_purge_only_due_and_rechecks_after_cancellation(trash_tree, monkeypatch):
    from mato_loop_backend.api import trash_retention

    tree = trash_tree
    db = tree.db
    ids = [row[0].id for row in tree.records]
    past = datetime.now(UTC) - timedelta(days=1)
    tree.records[0][0].delete_at = past
    rescued = ChatSession(user_id=tree.user.id, title="Restored during purge", delete_at=past)
    future = ChatSession(user_id=tree.user.id, title="Not due", delete_at=datetime.now(UTC) + timedelta(days=1))
    db.add_all([rescued, future])
    await db.commit()
    rescued_id, future_id = rescued.id, future.id
    for session_id in (rescued_id, future_id):
        tree.storage.provision(session_id)

    async def restore_before_final_lock(session_id):
        if session_id == rescued_id:
            item = await db.get(ChatSession, rescued_id)
            item.delete_at = None
            await db.commit()

    monkeypatch.setattr(AgentRuntime, "cancel_descendants", restore_before_final_lock)
    monkeypatch.setattr(trash_retention, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(trash_retention, "SessionStorage", lambda: tree.storage)
    await trash_retention.purge_expired()
    assert not list(await db.scalars(select(ChatSession.id).where(ChatSession.id.in_(ids))))
    assert all(not tree.storage.session_path(session_id).exists() for session_id in ids)
    assert set(await db.scalars(select(ChatSession.id).where(ChatSession.id.in_((rescued_id, future_id))))) == {rescued_id, future_id}
    assert all(tree.storage.session_path(session_id).exists() for session_id in (rescued_id, future_id))


@pytest.mark.parametrize("path_state,mode", [
    (state, mode) for state in ("present", "missing", "unavailable", "replaced")
    for mode in ("manual", "automatic")
] + [("unavailable", "keep"), ("missing", "project")])
async def test_trash_purge_honors_existing_worktree_selection(trash_tree, client, monkeypatch, path_state, mode):
    from mato_loop_backend.api import trash_retention
    from mato_loop_backend.sessions import coding

    db = trash_tree.db
    item = trash_tree.records[0][0]
    agent = ExecutionAgent(id=uuid4(), user_id=trash_tree.user.id, alias="Test workstation")
    db.add(agent)
    await db.flush()
    item.preferred_execution_agent_id = agent.id
    item.current_directory = "/worktree"
    if mode == "project":
        project = Project(user_id=trash_tree.user.id, name="Project in trash")
        db.add(project)
        await db.flush()
        item.project_id = project.id
    await db.commit()
    session_id = item.id
    info = coding.RepositoryResult(repository="/worktree", commonDirectory="/project/.git",
        gitDirectory="/project/.git/worktrees/worktree", remotes=[], defaultRemote=None, defaultBranch="main", branch="task",
        worktrees=[{"path": "/project", "main": True, "branch": "main", "locked": False},
                   {"path": "/worktree", "main": False, "branch": "task", "locked": False}])
    token = coding.worktree_removal_token(item, info, [], 1.0)
    monkeypatch.setattr(coding, "session_worktree", AsyncMock(return_value=info))
    monkeypatch.setattr(coding, "sessions_in_worktree", AsyncMock(return_value=[]))
    remove = AsyncMock(return_value=coding.WorktreeRemovedResult(removed=True))

    async def request(operation, arguments, result_type, **kwargs):
        if operation == "git.worktree.remove":
            return await remove(arguments)
        path = arguments["path"]
        if path == "/worktree" and path_state in {"missing", "unavailable"}:
            raise ExecutionClientError("file.pathNotFound" if path_state == "missing" else "executionAgent.unavailable")
        return result_type(path=path, kind="directory" if path == "/worktree" else "file", size=None,
                           modifiedAt=2 if path_state == "replaced" else 1)

    monkeypatch.setattr(coding, "coding_client", AsyncMock(return_value=SimpleNamespace(request=request)))
    response = await client.delete(f"/api/sessions/{session_id}", params={"permanent": False})
    assert response.status_code == 204
    await db.refresh(item)
    item.trash_worktree_removal = {"agentId": str(agent.id), "path": "/worktree", "impact": token}
    await db.commit()
    remove.assert_not_awaited()

    blocked = path_state in {"unavailable", "replaced"} and mode != "keep"
    if mode == "automatic":
        item.delete_at = datetime.now(UTC) - timedelta(days=1)
        await db.commit()
        monkeypatch.setattr(trash_retention, "AsyncSessionFactory", lambda: nullcontext(db))
        monkeypatch.setattr(trash_retention, "SessionStorage", lambda: trash_tree.storage)
        await trash_retention.purge_expired()
    elif mode == "project":
        project_url = f"/api/projects/{project.id}"
        assert (await client.delete(project_url, params={"permanent": False})).status_code == 204
        preview = (await client.get(f"{project_url}/delete-impact")).json()
        response = await client.delete(project_url, params={"permanent": True, "automationImpact": preview["automationImpact"]})
        assert response.status_code == 204
    else:
        response = await client.delete(f"/api/sessions/{session_id}", params={"permanent": True, "keepWorktree": mode == "keep"})
        assert response.status_code == (409 if blocked else 204)

    remains = await db.scalar(select(ChatSession.id).where(ChatSession.id == session_id)) is not None
    assert remains == blocked
    assert remove.await_count == int(path_state == "present")
    if path_state == "present":
        assert remove.await_args.args[0]["expectedRegistration"] == 1.0


@pytest.mark.parametrize("outcome", ["restored", "offline", "blocked"])
async def test_trash_removes_worktree_immediately_and_restores_session(trash_tree, client, monkeypatch, outcome):
    from mato_loop_backend.sessions import coding, service

    db = trash_tree.db
    item = trash_tree.records[0][0]
    agent = ExecutionAgent(user_id=item.user_id, alias="Workstation")
    db.add(agent)
    await db.flush()
    project = Project(user_id=item.user_id, name="Worktree project",
                      default_execution_agent_id=agent.id, default_current_directory="/repo")
    db.add(project)
    await db.flush()
    item.project_id = project.id
    item.preferred_execution_agent_id = agent.id
    item.current_directory = "/worktree"
    item.coding_workspace = {
        "executionAgentId": str(agent.id), "baseCommit": "b" * 40,
        "gitDirectory": "/repo/.git/worktrees/old",
    }
    item.session_profile = {"worktrees_enabled": True}
    session_id = item.id
    await db.commit()

    info = coding.RepositoryResult(repository="/worktree", commonDirectory="/repo/.git",
        gitDirectory="/repo/.git/worktrees/old", remotes=[],
        defaultRemote=None, defaultBranch="main", branch=None, worktrees=[
            {"path": "/repo", "main": True, "branch": "main", "locked": False},
            {"path": "/worktree", "main": False, "branch": None, "locked": False},
        ])
    token = coding.worktree_removal_token(item, info, [item], 1.0)
    monkeypatch.setattr(coding, "session_worktree", AsyncMock(return_value=info))
    monkeypatch.setattr(coding, "worktree_registration", AsyncMock(return_value=1.0))
    monkeypatch.setattr(service, "validate_execution_preferences", AsyncMock(side_effect=lambda db, user, agent, path: (path, "auto")))
    commit = "a" * 40

    async def request(operation, arguments, result_type, **kwargs):
        if operation == "git.worktree.remove":
            if outcome == "blocked":
                raise ExecutionClientError("git.worktreeLocked")
            return result_type(removed=True, headCommit=commit)
        if outcome == "offline":
            raise ExecutionClientError("executionAgent.unavailable")
        assert operation == "git.worktree" and arguments["restoreCommit"] == commit
        return result_type(repository="/repo", commonDirectory="/repo/.git", path=arguments["destinations"][0],
                           gitDirectory="/repo/.git/worktrees/new", branch=None, baseCommit=commit, targetBranch="main")

    execution = AsyncMock(side_effect=request)
    monkeypatch.setattr(coding, "coding_client", AsyncMock(return_value=SimpleNamespace(request=execution)))
    monkeypatch.setattr(coding, "inspect_repository", AsyncMock(return_value=info.model_copy(update={
        "repository": "/repo", "git_directory": "/repo/.git", "worktree_root": "/managed", "project_worktree_directory": "/managed/project",
    })))
    response = await client.delete(f"/api/sessions/{session_id}", params={"permanent": False, "worktreeImpact": token})
    assert execution.await_args.args[0] == "git.worktree.remove"
    if outcome == "blocked":
        assert response.status_code == 409
        await db.rollback()
        await db.refresh(item)
        assert item.delete_at is None and item.current_directory == "/worktree"
        return
    assert response.status_code == 204
    assert item.delete_at is not None and item.current_directory == "/repo"
    response = await client.post(f"/api/trash/sessions/{session_id}/restore")
    assert response.status_code == 200
    assert response.json() == {"worktreeRestored": outcome == "restored"}
    assert item.delete_at is None
    if outcome == "restored":
        assert item.current_directory == execution.await_args.args[1]["destinations"][0]
        assert item.coding_workspace["baseCommit"] == "b" * 40
    else:
        assert item.current_directory == "/repo"
        assert item.coding_workspace["worktreeRecovery"]["baseCommit"] == "b" * 40


async def test_trash_pauses_automations_and_restore_skips_missed_schedules(trash_tree, client):
    tree = trash_tree
    db = tree.db
    session = tree.records[0][0]
    past = datetime.now(UTC) - timedelta(days=1)
    automation = await AutomationService.create(db, user_id=tree.user.id, session_id=session.id,
        name="Report", task="Report", enabled=True, schedules=[{"run_at": past, "enabled": True}], now=past - timedelta(seconds=1))
    queued = await AutomationService.enqueue_manual(db, automation.id, tree.user.id)
    assert (await client.delete(f"/api/sessions/{session.id}")).status_code == 204
    session.trash_worktree_removal = {"impact": "a" * 64}
    await db.commit()
    await db.refresh(queued)
    assert queued.status == "cancelled"
    with pytest.raises(AutomationError, match="session.inTrash"):
        await AutomationService.enqueue_manual(db, automation.id, tree.user.id)
    assert await AutomationService.enqueue_due(db) == 0
    assert (await client.post(f"/api/trash/sessions/{session.id}/restore")).status_code == 204
    await db.refresh(session)
    assert session.trash_worktree_removal is None
    assert automation.enabled
    assert await AutomationService.enqueue_due(db) == 0
    assert list(await db.scalars(select(AutomationRun.id).where(AutomationRun.automation_id == automation.id))) == [queued.id]


async def test_automation_waits_for_voice_work_reservation_not_connection(tree, monkeypatch):
    db = tree.db
    session = tree.records[0][0]
    other = ChatSession(user_id=tree.user.id, title="Ready")
    now = datetime.now(UTC)
    voice = VoiceConnection(session_id=session.id, user_id=tree.user.id, provider_id=uuid4(), model_id=uuid4(),
                            status="active", lease_until=now + timedelta(minutes=5))
    reservation = VoiceDelegation(user_id=tree.user.id, source_session_id=session.id)
    db.add_all([other, voice, reservation])
    await db.flush()
    for target in (session, other):
        item = await AutomationService.create(db, user_id=tree.user.id, session_id=target.id,
            name="Check", task="Check", enabled=True, schedules=[])
        run = await AutomationService.enqueue_manual(db, item.id, tree.user.id)
        if target is session:
            run.created_at = now - timedelta(minutes=1)
    start = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "start", start)
    await AutomationService.process_next(db)
    reservation.active = False
    await db.flush()
    await AutomationService.process_next(db)
    assert [call.args[1] for call in start.await_args_list] == [other, session]


@pytest.fixture
async def managed_hooks(tree, client, monkeypatch, tmp_path):
    from mato_loop_backend import relay, security, webhook_events
    from mato_loop_backend.api.routes import automations, webhooks
    from mato_loop_backend.api.routes import relay as admin

    @asynccontextmanager
    async def session_factory():
        yield tree.db

    cipher = security.CredentialCipher(tmp_path / "key")
    monkeypatch.setattr(security, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(admin, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(webhook_events, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(relay, "AsyncSessionFactory", session_factory)
    app = client._transport.app
    for module in (admin, webhooks, webhook_events, automations):
        app.include_router(module.router, prefix="/api")
    item = await AutomationService.create(
        tree.db, user_id=tree.user.id, session_id=tree.records[0][0].id,
        name="Hook", task="Review the change", enabled=True, schedules=[], notification_mode="errors_only",
    )
    return f"/api/automations/{item.id}/webhook"


async def test_signed_webhook_only_enqueues_its_mapped_automation_once(client, managed_hooks):
    settings = {"source": "local", "auth": "hmac"}
    assert (await client.put(managed_hooks, json={**settings, "action": "notify"})).status_code == 422
    saved = await client.put(managed_hooks, json=settings)
    assert "action" not in saved.json()["hook"] and "history" not in saved.json()
    url = saved.json()["hook"]["url"]
    body = b'{"action":"opened","automation_id":"ignored"}'
    signature = hmac.digest(saved.json()["secret"].encode(), body, "sha256").hex()
    signed = {"x-hub-signature-256": "sha256=" + signature, "x-github-delivery": str(uuid4())}
    assert (await client.post(url, content=body)).status_code == 401
    for _ in range(2):
        assert (await client.post(url, content=body, headers=signed)).status_code == 202
    row, = (await client.get(managed_hooks.removesuffix("/webhook") + "/runs?summary=true")).json()["items"]
    assert row["status"] == "queued"


@pytest.mark.parametrize("policy, queued", [("skip", 1), ("queue", 3), ("merge", 1)])
async def test_automation_overlaps_preserve_delivery_identity(client, managed_hooks, policy, queued):
    base = managed_hooks.removesuffix("/webhook")
    item = (await client.get(base)).json()
    updated = await client.put(base, json={
        "expectedRevision": item["revision"], "name": item["name"], "task": item["task"],
        "overlap": policy, "schedules": [],
    })
    assert updated.json()["overlap"] == policy
    hook = (await client.put(managed_hooks, json={"source": "local", "auth": "bearer"})).json()
    for number in (1, 2, 2, 3):
        headers = {"Authorization": "Bearer " + hook["secret"], "Idempotency-Key": f"delivery-{number}"}
        assert (await client.post(hook["hook"]["url"], json={"n": number}, headers=headers)).status_code == 202
    rows = (await client.get(base + "/runs?summary=true")).json()["items"]
    assert len(rows) == 3 and sum(row["status"] == "queued" for row in rows) == queued
    assert sum(row["merged"] for row in rows) == (2 if policy == "merge" else 0)
    if policy == "merge":
        target = next(row for row in rows if row["status"] == "queued")
        event = (await client.get(base + "/runs/" + target["id"])).json()["definition"]["event"]
        assert [event["payload"], *event["additionalPayloads"]] == [{"n": 1}, {"n": 2}, {"n": 3}]


async def test_direct_reminders_have_history_without_agent(tree, client, managed_hooks, monkeypatch):
    from mato_loop_backend.notifications import Notification, NotificationService

    deliver = AsyncMock()
    monkeypatch.setattr(NotificationService, "deliver_after_commit", deliver)
    now = datetime.now(UTC)
    saved = (await client.post("/api/automations", json={
        "sessionId": str(tree.records[0][0].id), "name": "Pause", "task": "Erinnerung", "action": "notify",
        "schedules": [{"runAt": (now + timedelta(minutes=5)).isoformat()}],
    })).json()
    base = "/api/automations/" + saved["id"]
    hook = (await client.put(base + "/webhook", json={"source": "local", "auth": "bearer"})).json()
    await client.post(hook["hook"]["url"], json={"action": "agent"}, headers={"Authorization": "Bearer " + hook["secret"]})
    await client.post(base + "/runs", json={"expectedRevision": saved["revision"]})
    await AutomationService.enqueue_due(tree.db, now=now + timedelta(minutes=6))
    rows = (await client.get(base + "/runs?summary=true")).json()["items"]
    assert {row["trigger"] for row in rows if row["directNotification"]} == {"manual", "scheduled", "webhook"}
    assert deliver.await_count == 3
    assert (await tree.db.get(Notification, deliver.await_args.args[0])).body == "Erinnerung"


async def test_mixed_webhook_upgrade_preserves_route_and_retries(tree, client, managed_hooks, monkeypatch):
    import runpy
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from mato_loop_backend import relay
    from mato_loop_backend.notifications import NotificationService

    def upgrade(connection):
        with Operations.context(MigrationContext.configure(connection)):
            runpy.run_path(Path(__file__).parents[1] / "alembic/versions/5091955578b2_unify_webhook_actions.py")["upgrade"]()

    settings = {"source": "local", "auth": "bearer"}
    saved = (await client.put(managed_hooks, json=settings)).json()
    url = saved["hook"]["url"]
    headers = {"Authorization": "Bearer " + saved["secret"], "Idempotency-Key": "old"}
    original = managed_hooks.removesuffix("/webhook")
    await client.post(url, json={}, headers=headers)
    hook = await relay.hook_for(tree.db, tree.user.id, UUID(original.split("/")[-1]))
    hook.metadata_json = {**hook.metadata_json, "action": "notify"}
    await tree.db.flush()
    await (await tree.db.connection()).run_sync(upgrade)
    await tree.db.refresh(hook)
    target = f"/api/automations/{hook.label}"
    assert (await client.get(original)).json()["action"] == "agent"
    assert (await client.get(target)).json()["action"] == "notify"
    assert (await client.put(target + "/webhook", json=settings)).json()["hook"]["url"] == url
    deliver = AsyncMock()
    monkeypatch.setattr(NotificationService, "deliver_after_commit", deliver)
    for key in ("old", "new"):
        headers["Idempotency-Key"] = key
        assert (await client.post(url, json={}, headers=headers)).status_code == 202
    deliver.assert_awaited_once()


async def test_local_webhook_owner_rotation_and_notification(tree, client, managed_hooks, monkeypatch):
    from mato_loop_backend.notifications import Notification, NotificationService

    deliver = AsyncMock()
    monkeypatch.setattr(NotificationService, "deliver_after_commit", deliver)
    path = managed_hooks
    payload = {"source": "local", "auth": "bearer", "match": {"state": "down"}}
    saved = await client.put(path, json=payload)
    base = path.removesuffix("/webhook")
    item = (await client.get(base)).json()
    await client.put(base, json={"expectedRevision": item["revision"], "name": "Hook", "task": "Info",
                                 "action": "notify", "schedules": []})
    assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
    url = saved.json()["hook"]["url"]
    auth = {"Authorization": "Bearer " + saved.json()["secret"]}
    assert "secret" not in (await client.get(path)).json()
    sample = await client.post(path + "/test", json={"payload": {"state": "up"}})
    assert sample.json()["test"] == {"matched": False}
    assert (await client.post(url, json={})).status_code == 401
    assert (await client.post(url, json={"state": "up"}, headers=auth)).status_code == 202
    assert not (await client.get(base + "/runs?summary=true")).json()["items"]
    for _ in range(2):
        event = await client.post(url, json={"state": "down", "message": "offline"}, headers=auth)
        assert event.status_code == 202
    assert deliver.await_count == 2
    notice = await tree.db.get(Notification, deliver.await_args.args[0])
    assert notice.body == "offline" and notice.user_id == tree.user.id
    run = await tree.db.get(AutomationRun, notice.automation_run_id)
    assert run.status == "completed" and not run.agent_run_id
    rotated = await client.put(path, json={**payload, "rotate": True})
    assert rotated.json()["hook"]["url"] != url
    assert (await client.post(url, json={}, headers=auth)).status_code == 404
    assert (await client.post(rotated.json()["hook"]["url"], json={}, headers=auth)).status_code == 401
    client._transport.app.dependency_overrides[require_user] = lambda: tree.foreign
    assert (await client.delete(path)).status_code == 404


@pytest.mark.parametrize("failure", ["sync", "commit"])
async def test_pairing_never_confirms_a_failed_setup(tree, managed_hooks, monkeypatch, failure):
    from mato_loop_backend import relay
    from mato_loop_backend.api.errors import ApiError
    from mato_loop_backend.api.routes import relay as admin

    request = admin.PairRequest(publicUrl="https://relay.example.test", code="ABCD-EFGH-JKLM")
    exchange = AsyncMock(return_value="1.0")
    monkeypatch.setattr(relay, "exchange", exchange)
    if failure == "sync":
        monkeypatch.setattr(relay, "sync", AsyncMock(side_effect=ApiError(502, "relay.unavailable")))
    else:
        monkeypatch.setattr(tree.db, "commit", AsyncMock(side_effect=RuntimeError("Commit failed")))
    with pytest.raises(ApiError if failure == "sync" else RuntimeError):
        await admin.pair(request, tree.db)
    assert not any(c.args[2] == "pair/confirm" for c in exchange.await_args_list)


async def test_managed_relay_pair_sync_and_revoke(tree, client, managed_hooks, monkeypatch):
    from mato_loop_backend import relay, webhook_events
    from mato_loop_backend.api.routes import relay as admin
    from mato_loop_backend.security import require_admin

    path = managed_hooks
    assert (await client.get("/api/relay")).status_code == 403
    client._transport.app.dependency_overrides[require_admin] = lambda: tree.user
    origin = "https://relay.example.test"
    callback = "https://private.example.test/api/mcp/oauth/callback"
    monkeypatch.setattr(relay, "browser_origin", AsyncMock(return_value="https://private.example.test"))
    exchange = AsyncMock(return_value="1.0")
    monkeypatch.setattr(relay, "exchange", exchange)
    configuration = {"oauthEnabled": True, "webhooksEnabled": True, "teams": None}
    pair = {"publicUrl": origin, "code": "abcdefghjklm", "config": configuration}
    assert (await client.post("/api/relay/pair", json={**pair, "publicUrl": "http://test"})).status_code == 422
    saved_credentials = AsyncMock(wraps=admin.store_credential)
    monkeypatch.setattr(admin, "store_credential", saved_credentials)
    paired = await client.post("/api/relay/pair", json=pair)
    saved_credentials.assert_awaited_once()
    assert paired.json()["paired"] and "token" not in paired.json()
    assert paired.json()["oauthEnabled"] and paired.json()["webhooksEnabled"]
    assert [entry.args[1:] for entry in exchange.await_args_list] == [
        ("POST", "pair"), ("GET", "status"), ("PUT", "config"), ("PUT", "pair/confirm"),
    ]
    assert exchange.await_args_list[0].kwargs["body"]["code"] == "ABCD-EFGH-JKLM"
    assert (await client.post("/api/relay/pair", json=pair)).status_code == 409
    assert exchange.await_args_list[2].kwargs["body"]["callbackUrl"] == callback
    assert await relay.managed_metadata_url(tree.db, callback) == origin + "/mcp/oauth/client-metadata"
    saved = await client.put(path, json={"source": "relay", "auth": "hmac"})
    route = saved.json()["hook"]["url"].split("/")[-1]
    assert exchange.await_args.kwargs["body"]["routes"][0]["route"] == route
    status_url = path.removesuffix("/webhook") + "/status"
    assert (await client.get(status_url)).json()["effectiveState"]["enabled"]
    assert (await client.post(f"/api/webhooks/{route}", json={})).status_code == 404
    assert await webhook_events.admit(route, "a" * 64, {}, pair=uuid4()) == 404
    body = '{"action":"opened"}'
    delivery = {"route": route, "id": "a" * 64, "digest": hashlib.sha256(body.encode()).hexdigest(), "body": body}
    acknowledgements = []

    async def handle(request):
        if request.method == "GET":
            return httpx.Response(200, json=[delivery])
        history = (await client.get(path.removesuffix("/webhook") + "/runs?summary=true")).json()["items"]
        assert [row["status"] for row in history] == ["queued"]
        acknowledgements.append(request.url.path)
        return httpx.Response(204)

    http_client = httpx.AsyncClient
    monkeypatch.setattr(webhook_events.httpx, "AsyncClient", lambda **kw: http_client(transport=httpx.MockTransport(handle), **kw))
    await webhook_events.poll_relay()
    await webhook_events.poll_relay()  # A lost acknowledgement must not cause another run.
    assert acknowledgements == [f"/webhook-relay/v1/deliveries/{route}/{delivery['id']}"] * 2
    await relay.reconcile()
    changed = Mock(wraps=admin.record_change)
    monkeypatch.setattr(admin, "record_change", changed)
    await client.put("/api/relay/config", json={**configuration, "webhooksEnabled": False})
    changed.assert_called_once_with(tree.db, tree.user.id, "automations")
    assert (await client.delete("/api/relay/pair")).json()["paired"] is False
    assert (await client.get(path)).json()["hook"] is None
    assert not (await client.get(status_url)).json()["effectiveState"]["enabled"]

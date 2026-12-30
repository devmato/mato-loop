import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import mato_loop_backend.agent.loop as mock_agent_loop
import mato_loop_backend.agent.run_support as mock_agent_run_support
import mato_loop_backend.agent.runtime as mock_agent_runtime
import mato_loop_backend.agent.summarization as mock_agent_summarization
import mato_loop_backend.agent.titles as mock_agent_titles
from mato_loop_backend.agent import run_wait, subagents
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    _model_tool_calls,
    command_message_content,
)
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_support import (
    RUN_PHASES,
    _persist_edited_tool_arguments,
    _public_reasoning_payload,
    _public_run_error,
    _publish_run_phase,
    _safe_tool_arguments,
)
from mato_loop_backend.agent.run_timing import run_timing_payload, transition_run_status
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.agent.session_settings import RunSessionSettings
from mato_loop_backend.events import RunEventBroker, run_events
from mato_loop_backend.execution import (
    ExecutionClient,
    WorkspaceStatResult,
    execution_agent_connections,
)
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.media.attachments import AttachmentInput
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    AutomationRun,
    ChatSession,
    ExecutionAgent,
    Message,
    QuestionRequest,
    TitleGenerationStatus,
)
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionRequest,
    execution_directory_permission,
)
from mato_loop_backend.providers.base import (
    ProviderError,
    ProviderResult,
    PublicReasoning,
    ToolCall,
)
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.settings import (
    AgentRuntimeSettings,
    AiSettings,
    IntegrationSettings,
    SettingsStore,
    ToolExecutionPolicy,
    ToolSettings,
    TrustLevel,
)
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    LlmProviderConfig,
    ModelConfig,
    build_profile,
)
from mato_loop_backend.tools.arguments import QuestionArguments, TaskArguments, TaskStopArguments

pytestmark = pytest.mark.usefixtures("no_active_voice")


@pytest.fixture(autouse=True)
def prepared_execution(monkeypatch):
    # These tests isolate event delivery; execution prerequisites have their own coverage.
    monkeypatch.setattr(AgentRuntime, "_prepare_run", AsyncMock())


@pytest.mark.parametrize("foreign_run", [False, True])
async def test_terminalization_pairs_reused_ids_with_latest_own_batch(foreign_run) -> None:
    session_id, run_id = uuid4(), uuid4()
    earlier_run_id = uuid4() if foreign_run else run_id
    records = [
        Message(id=uuid4(), session_id=session_id, role="assistant", tool_calls=[{"id": "reused"}],
                provider_data={"_matoloop": {"runId": str(earlier_run_id)}}),
        Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="reused",
                provider_data={"_matoloop": {"runId": str(earlier_run_id)}}),
        Message(id=uuid4(), session_id=session_id, role="assistant", trust_level="private",
                tool_calls=[{"id": "reused"}, {"id": "done"}, {"id": "queued", "name": "edit_file"}],
                provider_data={"_matoloop": {"runId": str(run_id)}}),
        Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="done",
                provider_data={"_matoloop": {"runId": str(run_id)}}),
    ]
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = Mock(all=lambda: [
        item for item in records if item.provider_data["_matoloop"]["runId"] == str(run_id)
    ])

    await AgentRuntime._terminalize_incomplete_tool_calls(db, session_id, run_id=run_id)

    inserted = db.add_all.call_args.args[0]
    assert [(item.tool_call_id, json.loads(item.content)["error"]["code"])
            for item in inserted] == [("reused", "tool.executionInterrupted"), ("queued", "tool.executionInterrupted")]
    assert inserted[1].provider_data["_matoloop"]["toolName"] == "edit_file"


def test_run_timing_sums_active_segments_and_excludes_user_waits() -> None:
    started_at = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    run = AgentRun(id=uuid4(), session_id=uuid4(), status="queued")

    transition_run_status(run, "running", now=started_at)
    transition_run_status(run, "waiting_approval", now=started_at + timedelta(seconds=2))
    transition_run_status(run, "running", now=started_at + timedelta(hours=2))
    assert run_timing_payload(
        run, now=started_at + timedelta(hours=2, seconds=1)
    ) == {
        "activeDurationMs": 3_000,
        "activeDurationRunning": True,
        "activeTimingRevision": 3,
    }
    transition_run_status(run, "waiting_input", now=started_at + timedelta(hours=2, seconds=3))
    transition_run_status(run, "running", now=started_at + timedelta(hours=3))
    transition_run_status(run, "completed", now=started_at + timedelta(hours=3, seconds=4))

    assert run.active_duration_ms == 9_000
    assert run.active_started_at is None
    assert run.active_timing_revision == 6


async def test_run_duration_is_merged_into_result_message_metadata() -> None:
    message = Message(
        id=uuid4(),
        session_id=uuid4(),
        role="assistant",
        provider_data={
            "provider": "private",
            "_matoloop": {"performance": {"providerDurationMs": 400}},
        },
    )
    run = AgentRun(
        id=uuid4(),
        session_id=message.session_id,
        result_message_id=message.id,
        active_duration_ms=9_000,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = message

    await AgentRuntime._persist_run_duration(db, run)

    assert message.provider_data == {
        "provider": "private",
        "_matoloop": {
            "performance": {"providerDurationMs": 400, "activeDurationMs": 9_000}
        },
    }


@pytest.mark.parametrize("clean", [True, False])
async def test_run_reports_new_and_reedited_git_files_without_tool_actions(monkeypatch, clean) -> None:
    from mato_loop_backend.execution.git import GitReviewResponse

    session = ChatSession(id=uuid4(), user_id=uuid4())
    agent = ExecutionAgent(id=uuid4(), user_id=session.user_id, revision=1)
    message = Message(id=uuid4(), session_id=session.id, role="assistant", content="Done", created_at=datetime.now(UTC))
    run = AgentRun(session_id=session.id, result_message_id=message.id, execution_agent_id=agent.id,
                   execution_agent_revision=1, current_directory_snapshot="/repo", execution_operations=["git.review.head"])
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, *args, **kwargs: {Message: message, ChatSession: session, ExecutionAgent: agent}[model]
    monkeypatch.setattr(mock_agent_runtime, "group_allows_computer", AsyncMock(return_value=True))
    file = dict(path="a", status="modified", additions=1, deletions=1, revision="a" * 64)
    files = [file, {**file, "path": "b"}]
    state = dict(repository="/repo", baseCommit="1" * 40, truncated=False)
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(side_effect=[
        GitReviewResponse(**state, files=[] if clean else files),
        GitReviewResponse(**state, files=[{**file, "revision": None}, {**files[1], "revision": "b" * 64}]),
    ]))

    for capability in ("filesystem.read", "shell.read", "shell.write", "filesystem.write"):
        await AgentRuntime._start_git_tracking(db, run, PermissionRequest(
            capability=capability, resource_type="execution_directory", resource_scope="/repo",
            action_kind="test", risk_level="low", title="", summary="", approval_details={"shellAnalysisComplete": True},
        ))
        if capability.endswith(".read"):
            ExecutionClient.request.assert_not_awaited()
    await AgentRuntime._persist_run_duration(db, run)

    assert message_payload(message, compact=True)["gitChanges"] == {
        "executionAgentId": str(agent.id), "repository": "/repo",
        "files": [{"path": path, "status": "modified"} for path in ("ab" if clean else "b")],
    }


async def test_run_phase_event_has_stable_language_neutral_payload(monkeypatch) -> None:
    published = []

    async def publish(run_id, event) -> None:
        published.append((run_id, event))

    monkeypatch.setattr(run_events, "publish", publish)
    run_id = uuid4()

    await _publish_run_phase(
        run_id,
        "processing_tool",
        tool="read_file",
        toolCallId="call-1",
        index=0,
        total=2,
        toolDisplay={
            "group": "filesystem", "groupLabel": "Dateisystem", "icon": "folder",
            "emoji": "📁", "label": "Pfad lesen", "summary": "notes.txt",
        },
    )

    started_at = published[0][1].pop("startedAt")
    assert isinstance(started_at, str)
    assert started_at.endswith("+00:00")
    assert published == [
        (
            run_id,
                {
                    "type": "run.phase",
                    "phase": "processing_tool",
                    "activityLabel": "Pfad lesen",
                "tool": "read_file",
                "toolDisplay": {
                    "group": "filesystem", "groupLabel": "Dateisystem", "icon": "folder",
                    "emoji": "📁", "label": "Pfad lesen", "summary": "notes.txt",
                },
                "toolCallId": "call-1",
                "index": 0,
                "total": 2,
            },
        )
    ]
    assert RUN_PHASES == {
        "preparing_context",
        "compacting_context",
        "waiting_model",
        "processing_tool",
        "waiting_input",
        "finalizing",
    }


async def test_unknown_run_phase_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown run phase"):
        await _publish_run_phase(uuid4(), "thinking_text")


async def test_runtime_rejects_inactive_user() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = False

    with pytest.raises(AgentRunError, match="auth.accountDisabled"):
        await AgentRuntime._ensure_user_active(db, uuid4())


def test_canonical_plan_needs_no_runtime_directory(tmp_path) -> None:
    session_id = uuid4()
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session_id)
    root_files = RootFileService(session_id, session_storage=storage)

    assert root_files.run_id is None

    path = "plan.md"
    run_id = uuid4()
    working = RootFileService(session_id, session_storage=storage, run_id=run_id)
    assert working.write_file("session", path, "# Plan") == path
    assert root_files.list_revisions(path) == ()
    working.finalize_run(run_id)
    assert root_files.read_bytes("session", path, limit=100) == b"# Plan"


@pytest.fixture
def delegated_runtime(monkeypatch):
    profile = build_profile()
    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Main", reasoning_effort="high",
                           agent_profile_id=BUILD_PROFILE_ID, web_search_policy="required")
    user = Message(id=uuid4(), session_id=session.id, role="user", content="Work",
                   provider_data={"_matoloop": {"activeFile": {"dirty": True, "path": "/work/code.py"}}})
    parent = AgentRun(
        id=uuid4(), session_id=session.id, input_message_id=user.id, status="running",
        model_config_id=uuid4(), model_name="Model", agent_profile_id=BUILD_PROFILE_ID,
        trust_level="public", pseudonymization_enabled=True, execution_agent_id=uuid4(),
        execution_agent_revision=3, current_directory_snapshot="/work", execution_operations=["shell.run"],
    )
    objects = {(type(item), item.id): item for item in (session, user, parent)}
    databases = []

    def add(item):
        if item.id is None:
            item.id = uuid4()
        item.created_at = datetime.now(UTC)
        if isinstance(item, (ApprovalRequest, QuestionRequest)):
            item.status = "pending"
        objects[type(item), item.id] = item

    def factory():
        db = AsyncMock(spec=AsyncSession)
        db.__aenter__.return_value = db
        db.get.side_effect = lambda model, key, **kw: objects.get((model, key))
        db.add.side_effect = add
        db.add_all.side_effect = lambda items: [add(item) for item in items]
        db.scalar.return_value = None
        async def scalar(statement):
            if "max(chat_sessions.spawn_index)" in str(statement):
                return max((item.spawn_index for (model, _), item in objects.items()
                            if model is ChatSession and item.spawned_by_run_id == parent.id), default=None)
            if "count(" in str(statement):
                return sum(
                    model is AgentRun and item.session_id != session.id
                    and item.status in {"queued", "running", "waiting_approval", "waiting_input"}
                    for (model, _key), item in objects.items()
                )
            if "FROM agent_runs" in str(statement):
                session_id = statement.compile().params["session_id_1"]
                return next((item for (model, _key), item in reversed(objects.items())
                             if model is AgentRun and item.session_id == session_id), None)
            if statement.column_descriptions[0]["entity"] is Message:
                params = statement.compile().params
                if "continuationRunId" not in params.values():
                    return None
                return next((item for (model, _key), item in reversed(objects.items())
                             if model is Message and item.session_id == params.get("session_id_1")
                             and (item.provider_data or {}).get("_matoloop", {}).get("continuationRunId") in params.values()), None)
            return None
        db.scalar.side_effect = scalar
        async def scalars(statement):
            session_id = statement.compile().params["session_id_1"]
            tools = [item for (model, _key), item in objects.items()
                     if model is Message and item.session_id == session_id and item.role == "tool"
                     and (item.provider_data or {}).get("_matoloop", {}).get("errorCode") not in {
                         "agent.toolCallLimitReached", "agent.outputLimitReached", "agent.repeatedToolCall", "tool.skippedAfterUserDenial",
                     }]
            return Mock(all=lambda: list(reversed(tools))[:6])
        db.scalars.side_effect = scalars
        databases.append(db)
        return db

    db = factory()
    db.scalar.return_value = 0
    monkeypatch.setattr(subagents, "AsyncSessionFactory", factory)
    monkeypatch.setattr(mock_agent_runtime.NotificationService, "deliver_message_after_commit", AsyncMock())
    current_tools = ToolSettings().select_trust(TrustLevel.PUBLIC)
    current_tools._agent_profile = profile
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible", trust_level=TrustLevel.PUBLIC,
                                 pseudonymization_enabled=True)
    model = ModelConfig(id=parent.model_config_id, provider_id=provider.id, model_id="test")
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(
        return_value=AiSettings(providers=[provider], models=[model], default_model_id=model.id),
    ))
    monkeypatch.setattr(
        subagents, "load_agent_profile_tools",
        AsyncMock(return_value=(current_tools, profile)),
    )
    monkeypatch.setattr(subagents, "load_effective_integrations", AsyncMock(return_value=mock_agent_run_support.IntegrationSettings()))
    _mock_value = factory
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(SessionStorage, "provision", Mock())
    monkeypatch.setattr(run_events, "register_subagent", Mock(), raising=False)
    monkeypatch.setattr(run_events, "unregister_subagent", Mock(), raising=False)
    monkeypatch.setattr(run_events, "publish", AsyncMock())
    for name in ("_transcribe_voice_messages", "_finalize_run_files", "_persist_run_duration",
                 "_terminalize_incomplete_tool_calls"):
        monkeypatch.setattr(AgentRuntime, name, AsyncMock())

    async def delegate(task=None, *, max_tool_calls=None, tool_settings=None, integration_settings=None, tool_names=None):
        selected_tools = tool_settings or ToolSettings().select_trust(TrustLevel.PUBLIC)
        selected_tools._agent_profile = profile
        return await subagents.run_task(
            AgentRuntime, db, parent, session,
            task or TaskArguments(description="Child", prompt="Inspect"),
            tool_call_id="task-1", tool_settings=selected_tools,
            tool_names=tool_names or {"task", "task_stop", "question", "write_file", "web_search"},
            integration_settings=integration_settings,
            max_tool_calls=max_tool_calls,
        )

    return session, parent, objects, databases, delegate


async def start_pair(delegate):
    return [json.loads((await delegate(TaskArguments(description=f"Task {i}", prompt=f"Translate text {i}"))).content)
            for i in range(2)]


async def finish_delegated_children(session, parent, db):
    await asyncio.gather(*(child.task for child in subagents._children[parent.id].values()))
    await subagents.deliver_updates(db, parent, session)
    return db.add.call_args.args[0].provider_data["_matoloop"]["subagentResults"]["tasks"]


@pytest.mark.parametrize("partial_failure", [False, True])
async def test_delegated_children_parallel_normal_lifecycle(monkeypatch, delegated_runtime, partial_failure):
    session, parent, objects, databases, delegate = delegated_runtime
    barrier = asyncio.Barrier(2)
    loop_databases = []

    async def execute(db, run, _visible):
        assert databases[0].commit.await_count >= 1
        assert databases[1].commit.await_count == 1
        loop_databases.append(db)
        await asyncio.wait_for(barrier.wait(), timeout=1)
        child_session = objects[ChatSession, run.session_id]
        if partial_failure and child_session.spawn_index == 1:
            raise AgentRunError("agent.emptyResponse")
        message = Message(id=uuid4(), session_id=run.session_id, role="assistant", content="x" * 12_001)
        db.add(message)
        run.result_message_id = message.id

    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    receipt = await start_pair(delegate)
    assert [(item["status"], "result" in item) for item in receipt] == [("queued", False)] * 2
    assert all("automatically" in item["guidance"] and "Do not poll" in item["guidance"] for item in receipt)
    result = await finish_delegated_children(session, parent, databases[0])
    assert result[0]["status"] == "completed"
    assert result[0]["truncated"] is True and len(result[0]["result"]) == 12_000
    assert result[1]["status"] == ("failed" if partial_failure else "completed")
    assert result[1]["errorCode"] == ("agent.emptyResponse" if partial_failure else None)
    assert len(loop_databases) == 2 and loop_databases[0] is not loop_databases[1]
    assert parent.status == "running"
    assert not subagents.has_children(parent.id)
    children = [obj for (model, key), obj in objects.items() if model is AgentRun and key != parent.id]
    for child in children:
        child_session = objects[ChatSession, child.session_id]
        assert child_session.parent_session_id == session.id
        assert child_session.spawned_by_run_id == parent.id
        assert child_session.spawned_by_tool_call_id == "task-1"
        assert child_session.memory_mode == "disabled" and child_session.web_search_policy == "available"
        assert child_session.reasoning_effort == "high"
        assert child.parent_run_id is None and child.session_id != parent.session_id
        assert child.input_message_id is not None and child.result_message_id is not None
        assert child.internal_transcript is None and child.internal_result is None
        for name in ("model_config_id", "model_name", "trust_level", "pseudonymization_enabled",
                     "execution_agent_id", "execution_agent_revision", "current_directory_snapshot", "execution_operations"):
            assert getattr(child, name) == getattr(parent, name)
        metadata = objects[Message, child.input_message_id].provider_data["_matoloop"]
        assert metadata["activeFile"]["dirty"] is True
        assert metadata["maxToolCallsByRun"] == {str(child.id): None}
        assert metadata["delegationCeiling"]["integrationIds"] == []
        assert metadata["delegationCeiling"]["toolNames"] == ["question", "web_search", "write_file"]


async def test_private_integration_marks_child_update_not_parent(monkeypatch, delegated_runtime):
    session, parent, objects, databases, delegate = delegated_runtime
    session.trust_level = "public"
    monkeypatch.setattr(AgentRuntime, "_execute_loop", AsyncMock())
    await delegate(TaskArguments(description="Check", prompt="Check the calendar"))
    child, = subagents._children[parent.id].values()
    objects[ChatSession, child.session_id].private_integration_data_used = True
    await finish_delegated_children(session, parent, databases[0])
    update = databases[0].add.call_args.args[0]
    assert update.trust_level == TrustLevel.PRIVATE and not session.private_integration_data_used


async def test_parallel_children_use_exact_parent_temp_inputs_without_approval(monkeypatch, delegated_runtime):
    session, parent, objects, databases, delegate = delegated_runtime
    agent = ExecutionAgent(id=parent.execution_agent_id, user_id=session.user_id, home_directory="/work",
                           external_filesystem_policy="ask")
    base = "/tmp/mato-loop"
    parent_root = f"{base}/{session.id}"
    paths = [f"{parent_root}/{name}" for name in ("layout.json", "differences.json", "regions.txt")]
    monkeypatch.setattr(execution_agent_connections, "system_info", lambda _: SimpleNamespace(temporary_directory=base))
    stat = AsyncMock(side_effect=lambda _, args, __: WorkspaceStatResult(
        path=args["path"], kind="file", size=1, modified_at=0.0,
    ))
    monkeypatch.setattr(ExecutionClient, "request", stat)
    parent.execution_operations = ["filesystem.stat", "filesystem.read"]
    settings = ToolSettings(public_permissions={"policies": {"filesystem.read": "ask", "filesystem.write": "ask"}})
    settings = settings.select_trust(TrustLevel.PUBLIC)
    profile = build_profile()
    settings._agent_profile = profile
    monkeypatch.setattr(mock_agent_runtime, "load_agent_profile_tools", AsyncMock(return_value=(settings, profile)))
    monkeypatch.setattr(mock_agent_runtime, "load_effective_integrations", AsyncMock(return_value=IntegrationSettings()))
    for db in databases:
        db.scalar.side_effect = lambda _: agent
    approval = AsyncMock(side_effect=AssertionError("Delegated input unexpectedly asked for approval"))
    monkeypatch.setattr(AgentRuntime, "_request_approval", approval)

    async def execute(db, run, _visible):
        child = objects[ChatSession, run.session_id]
        db.scalar.side_effect = lambda _: agent
        db.scalars.side_effect = lambda _: Mock(all=lambda: [])
        roots = RootFileService(child.id)

        async def authorize(path, capability="filesystem.read", resolution=None):
            name = "read" if capability == "filesystem.read" else "write_file"
            request = execution_directory_permission(agent.id, path, capability=capability, action_kind=name)
            return await AgentRuntime._authorize(
                db, run, child, ToolCall(name, name, {}), request, roots,
                check_only=resolution is None, approval_resolution=resolution,
            )

        for path in paths:
            resolution = {}
            assert await authorize(path, resolution=resolution) == PermissionDecision.ALLOW
            assert "delegated_input_file" in resolution
        assert await authorize(f"{parent_root}/other.json") == PermissionDecision.ASK
        assert await authorize(paths[0], "filesystem.write") == PermissionDecision.ASK
        child.preferred_execution_agent_id = uuid4()
        assert await authorize(paths[0]) == PermissionDecision.ASK

    session.preferred_execution_agent_id = agent.id
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    for i in range(3):
        result = await delegate(TaskArguments(description=f"OCR {i}", prompt="Check OCR", input_files=paths),
                                tool_names={"task", "read", "write_file"}, tool_settings=settings)
        assert not result.metadata.get("errorCode"), result.content
    await asyncio.gather(*(child.task for child in subagents._children[parent.id].values()))
    completed = await subagents.task_results(list(subagents._children[parent.id].values()))
    assert [item["status"] for item in json.loads(completed.content)["tasks"]] == ["completed"] * 3
    assert stat.await_count == 3 * len(paths)
    approval.assert_not_awaited()


async def test_reused_child_rejects_input_files_if_its_ceiling_excludes_read(monkeypatch, delegated_runtime):
    _session, _parent, _objects, _databases, delegate = delegated_runtime
    execute = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    monkeypatch.setattr(subagents, "validate_input_files", AsyncMock(return_value=None))
    initial = await delegate()
    child = json.loads(initial.content)
    await subagents._children[_parent.id][UUID(child["runId"])].task
    result = await delegate(TaskArguments(prompt="Read the input.", session_id=child["sessionId"],
                                          input_files=["/tmp/input.json"]), tool_names={"task", "read"})
    assert result.metadata.get("errorCode") == "tool.unavailable"


async def switch_parent_model(parent, session, db, *, available=True):
    from mato_loop_backend.settings import load_effective_ai

    ai = await load_effective_ai(db, session.user_id)
    parent.model_config_id = uuid4()
    parent.trust_level = "private" if parent.trust_level == "public" else "public"
    parent.pseudonymization_enabled = not parent.pseudonymization_enabled
    if available:
        ai.models.append(ai.models[0].model_copy(update={
            "id": parent.model_config_id, "model_id": "selected", "trust_level": TrustLevel(parent.trust_level),
            "pseudonymization_enabled": parent.pseudonymization_enabled,
        }))


@pytest.mark.parametrize("inherit", ["session", "active", "override"])
async def test_delegated_adaptive_uses_child_prompt_and_revalidates_on_resume(monkeypatch, delegated_runtime, inherit):
    from mato_loop_backend.agent import adaptive
    from mato_loop_backend.sessions.trust import handoff_model_binding
    from mato_loop_backend.settings import load_effective_ai

    session, parent, objects, databases, delegate = delegated_runtime
    ai = await load_effective_ai(databases[0], session.user_id)
    target = ModelConfig(provider_id=ai.providers[0].id, model_id="worker", trust_level=TrustLevel.PRIVATE,
                         pseudonymization_enabled=False)
    direct = {"model_id": str(ai.models[0].id)}
    owner = LlmProviderConfig(name="Router", adapter_type="adaptive", trust_level=TrustLevel.PRIVATE,
                              pseudonymization_enabled=False)
    virtual = ModelConfig(provider_id=owner.id, model_id="auto", config={
        "classifier": direct, "fast": direct, "thorough": direct, "expert": {"model_id": str(target.id)},
    })
    ai.models.extend([target, virtual])
    ai.providers.append(owner)
    if inherit != "override":
        ai.subagent_inheritance = inherit
        session.model_config_id = virtual.id
        objects[Message, parent.input_message_id].provider_data["_matoloop"].update(
            adaptive={"virtualId": str(virtual.id), "targetId": str(parent.model_config_id), "tier": "fast", "reasoningEffort": "low"},
            adaptiveBinding=handoff_model_binding(virtual, owner),
        )
    else:
        ai.subagent_model_id = virtual.id
    classify = AsyncMock(return_value=3)
    monkeypatch.setattr(adaptive.adaptive_classifier, "classify", classify)
    monkeypatch.setattr(adaptive, "load_effective_ai", load_effective_ai)

    async def prepare(db, run, *, input_message):
        child = objects[ChatSession, run.session_id]
        if inherit == "active":
            assert input_message.provider_data["_matoloop"]["virtualModelId"] == str(virtual.id)
            return
        assert input_message.provider_data["_matoloop"]["adaptiveBinding"] == handoff_model_binding(virtual, owner)
        db.execute.return_value = Mock()
        db.execute.return_value.tuples.return_value.all.return_value = []
        await adaptive.resolve_adaptive(db, child, run, input_message, ai, virtual, owner)

    monkeypatch.setattr(AgentRuntime, "_prepare_run", staticmethod(prepare))
    monkeypatch.setattr(AgentRuntime, "_execute_loop", AsyncMock())
    await delegate(TaskArguments(description="Audit", prompt="Check access control"))
    child, = subagents._children[parent.id].values()
    await finish_delegated_children(session, parent, databases[0])
    run = objects[AgentRun, child.run_id]
    if inherit == "active":
        selected = objects[ChatSession, child.session_id]
        assert (selected.model_config_id, selected.reasoning_effort) == (parent.model_config_id, "low")
        assert run.status == "completed"
        classify.assert_not_called()
        return
    assert (run.status, run.model_config_id, run.trust_level, run.pseudonymization_enabled) == (
        "completed", target.id, "private", False,
    )
    assert objects[ChatSession, child.session_id].model_config_id == virtual.id
    assert classify.await_args.kwargs["request"] == "Check access control"
    assert classify.await_args.kwargs["session_id"] == child.session_id
    target.enabled = False
    result = await delegate(TaskArguments(session_id=child.session_id, prompt="Repeat"))
    assert result.metadata["errorCode"] == "session.modelUnavailable"


@pytest.mark.parametrize("available", [True, False])
async def test_finished_child_inherits_selected_parent_model_without_fallback(monkeypatch, delegated_runtime, available):
    session, parent, objects, databases, delegate = delegated_runtime
    monkeypatch.setattr(AgentRuntime, "_execute_loop", AsyncMock())
    monkeypatch.setattr(subagents, "validate_input_files", AsyncMock(return_value=None))
    await delegate(tool_names={"task", "read"})
    child, = subagents._children[parent.id].values()
    await finish_delegated_children(session, parent, databases[0])
    await switch_parent_model(parent, session, databases[0], available=available)
    before = len(objects)
    result = await delegate(TaskArguments(prompt="Explain", session_id=child.session_id, input_files=["/tmp/input.json"]),
                            tool_names={"task", "read"})
    if not available:
        assert result.metadata.get("errorCode") == "session.modelUnavailable" and len(objects) == before
        return
    resumed, = subagents._children[parent.id].values()
    await finish_delegated_children(session, parent, databases[0])
    run = objects[AgentRun, resumed.run_id]
    ceiling = await subagents.delegation_snapshot(databases[0], run, objects[ChatSession, child.session_id])
    assert ceiling["delegatedInputFiles"]["trustLevel"] == parent.trust_level
    assert (run.session_id, run.model_config_id, run.trust_level, run.pseudonymization_enabled) == (
        child.session_id, parent.model_config_id, "private", False,
    )


def test_child_question_is_available_in_parent_but_not_to_foreign_public_reader():
    from mato_loop_backend.tools.sessions import _message_item

    update = Message(role="assistant", content="Update", provider_data={"_matoloop": {"subagentResults": {"tasks": [{
        "pendingQuestions": [{"question": "Private child question"}],
    }]}}})
    assert "Private child question" in command_message_content(update)
    assert "Private child question" not in command_message_content(update, target_trust_level=TrustLevel.PUBLIC)
    item, _ = _message_item(update, 1000, {}, TrustLevel.PRIVATE, reference_tool_results=False)
    assert "Private child question" in item["content"]


def test_repeated_permission_ceilings_stay_bounded_and_are_evaluated_once(monkeypatch):
    settings = ToolSettings().select_trust(TrustLevel.PUBLIC)
    offered = subagents.permission_snapshot(settings, {"webfetch"})
    settings.permissions.policies["network.fetch"] = ToolExecutionPolicy.ASK
    current = subagents.permission_snapshot(settings, {"webfetch"})
    snapshot = subagents.intersect_snapshots(current, offered)
    for _ in range(100):
        snapshot = subagents.intersect_snapshots(current, offered, snapshot)
    assert snapshot == {**current, "offeredCeiling": offered}
    resolve = Mock(wraps=mock_agent_run_support.resolve_tool_execution_policy)
    monkeypatch.setattr(mock_agent_run_support, "resolve_tool_execution_policy", resolve)
    request = PermissionRequest(capability="network.fetch", resource_type="url", resource_scope="https://example.org",
                                action_kind="fetch", risk_level="low", title="Read", summary="Read")
    policy = mock_agent_run_support._tool_policy(subagents.ceiling_settings(snapshot, TrustLevel.PUBLIC),
                                                IntegrationSettings(), request, snapshot=snapshot)
    assert policy == ToolExecutionPolicy.ASK and resolve.call_count == 2


async def test_delegation_intersects_live_spawn_scope_and_both_permission_ceilings(monkeypatch, delegated_runtime):
    from mato_loop_backend.permissions.resolution import resolve_tool_execution_policy
    from mato_loop_backend.settings import (
        IntegrationInstance,
        IntegrationSettings,
        ToolExecutionPolicy,
    )
    from mato_loop_backend.settings.effective import filter_agent_profile_integrations
    from mato_loop_backend.settings.models import AgentProfile, IntegrationPermissions

    _session, _parent, objects, _databases, delegate = delegated_runtime
    accounts = [IntegrationInstance(
        name=name, integration_type="calendar", adapter_type="caldav",
        config={"base_url": "https://example.org", "username": "user"}, credential_id=uuid4(),
    ) for name in ("A", "B", "New")]
    account_id = accounts[1].id
    offered_integrations = IntegrationSettings(instances=accounts[:2])
    live_integrations = IntegrationSettings(instances=accounts)
    profile = AgentProfile(name="Build", instructions="Follow the task.", integrationsEnabledByDefault=True,
                           maxSubagents=4)
    accounts[0].profile_permissions[profile.id] = IntegrationPermissions(available=False)
    offered_tools = ToolSettings(public_permissions={
        "policies": {"session.files.write": "ask", "network.fetch": "auto", "calendar.read": "auto"},
        "integration_policies": {str(account_id): {"calendar.read": "auto"}},
        "resource_policies": {str(account_id): {"old": {"calendar.read": "ask"}}},
    }).select_trust(TrustLevel.PUBLIC)
    live_tools = ToolSettings(public_permissions={
        "policies": {"session.files.write": "auto", "network.fetch": "ask", "calendar.read": "auto"},
        "integration_policies": {str(account_id): {"calendar.read": "auto"}},
        "resource_policies": {str(account_id): {"spawn": {"calendar.read": "ask"}}},
    }).select_trust(TrustLevel.PUBLIC)
    live_tools.tool_availability["question"] = False
    monkeypatch.setattr(subagents, "load_agent_profile_tools", AsyncMock(return_value=(live_tools, profile)))
    monkeypatch.setattr(subagents, "load_effective_integrations", AsyncMock(return_value=live_integrations))

    async def execute(db, run, _visible):
        # Reopening settings after persistence must not reopen the child snapshot.
        accounts[0].profile_permissions[profile.id].available = True
        live_tools.tool_availability["question"] = True
        metadata = objects[Message, run.input_message_id].provider_data["_matoloop"]
        snapshot = metadata["delegationCeiling"]
        assert snapshot["integrationIds"] == [str(account_id)]
        assert "question" not in snapshot["toolNames"]
        assert not {"task", "task_stop"}.intersection(snapshot["toolNames"])
        scoped = filter_agent_profile_integrations(live_integrations, profile, allowed_ids=subagents.integration_ceiling_ids(snapshot))
        assert [item.id for item in scoped.instances] == [account_id]
        reopened = ToolSettings(public_permissions={"policies": {
            "session.files.write": "auto", "network.fetch": "auto", "calendar.read": "auto",
        }}).select_trust(TrustLevel.PUBLIC)
        reopened.permissions.integration_policies[str(account_id)] = {"calendar.read": "auto"}
        bounded = subagents.apply_delegation_ceiling(reopened, snapshot)
        for capability in ("session.files.write", "network.fetch"):
            assert resolve_tool_execution_policy(bounded, capability).policy == ToolExecutionPolicy.ASK
        for resource in ("old", "spawn"):
            request = PermissionRequest(capability="calendar.read", resource_type="network_service", resource_scope=resource,
                                        action_kind="read", risk_level="low", title="Read", summary="Read",
                                        policy_integration_id=account_id, policy_resource_key=resource)
            assert mock_agent_run_support._tool_policy(subagents.ceiling_settings(snapshot, TrustLevel.PUBLIC), scoped, request, snapshot=snapshot) == ToolExecutionPolicy.ASK
            assert resolve_tool_execution_policy(bounded, "calendar.read", integration_id=account_id, resource_key=resource).policy == ToolExecutionPolicy.ASK
        assert resolve_tool_execution_policy(bounded, "calendar.read", integration_id=account_id, resource_key="other").policy == ToolExecutionPolicy.AUTO
        message = Message(id=uuid4(), session_id=run.session_id, role="assistant", content="Scoped result")
        db.add(message)
        run.result_message_id = message.id

    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    result = await delegate(tool_settings=offered_tools, integration_settings=offered_integrations,
                            tool_names={"task", "task_stop", "question", "write_file", "webfetch", "calendar_query_events"})
    await asyncio.gather(*(child.task for child in subagents._children[_parent.id].values()))
    completed = await subagents.task_results(list(subagents._children[_parent.id].values()))
    assert all(task["status"] == "completed" for task in json.loads(completed.content)["tasks"])
    subagents.load_agent_profile_tools.assert_awaited_once()
    subagents.load_effective_integrations.assert_awaited_once()
    child_id = json.loads(result.content)["sessionId"]
    followup = await delegate(TaskArguments(session_id=child_id, prompt="Check again."),
                              tool_settings=offered_tools, integration_settings=live_integrations,
                              tool_names={"task", "question", "write_file", "webfetch", "calendar_query_events"})
    assert json.loads(followup.content)["sessionId"] == child_id
    await asyncio.gather(*(child.task for child in subagents._children[_parent.id].values()))


@pytest.mark.parametrize("foreign_owner", [False, True])
@pytest.mark.parametrize("stop", [False, True])
async def test_delegation_rejects_unrelated_sessions_before_starting(delegated_runtime, foreign_owner, stop):
    session, _parent, objects, _databases, delegate = delegated_runtime
    target = ChatSession(id=uuid4(), user_id=uuid4() if foreign_owner else session.user_id,
                         parent_session_id=session.id if foreign_owner else uuid4())
    objects[ChatSession, target.id] = target
    before = len(objects)
    result = await delegate(TaskStopArguments(session_id=target.id) if stop else
                            TaskArguments(session_id=target.id, prompt="Do not send."))
    assert result.metadata["errorCode"] == "session.notFound" and len(objects) == before


@pytest.mark.parametrize("limited", [False, True])
async def test_child_failed_or_limited_handoff_keeps_bounded_tool_references(monkeypatch, delegated_runtime, limited):
    _session, _parent, objects, _databases, delegate = delegated_runtime

    async def execute(db, run, _visible):
        for index in range(7):
            db.add(Message(
                id=uuid4(), session_id=run.session_id, role="tool", tool_call_id=f"write-{index}", trust_level="public",
                content=f"result-{index}:" + "x" * 1_500,
                provider_data={"_matoloop": {"runId": str(run.id), "toolName": "write_file", "fileActions": [{"operation": "write", "root": "session", "path": f"{index}.txt"}]}},
            ))
        db.add(Message(id=uuid4(), session_id=run.session_id, role="tool", content="Rejected batch.",
                       provider_data={"_matoloop": {"errorCode": "agent.outputLimitReached"}}))
        if not limited:
            raise AgentRunError("agent.outputLimitReached")
        message = Message(id=uuid4(), session_id=run.session_id, role="assistant", content="Teilweise erledigt.",
                          provider_data={"_matoloop": {"completionCause": "agent.toolCallLimitReached"}})
        db.add(message)
        run.result_message_id = message.id

    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    await delegate(max_tool_calls=7)
    children = list(subagents._children[_parent.id].values())
    await asyncio.gather(*(child.task for child in children))
    results = json.loads((await subagents.task_results(children)).content)["tasks"]
    for result in results:
        assert result["status"] == ("completed" if limited else "failed")
        assert result["cause"]["code"] == ("agent.toolCallLimitReached" if limited else "agent.outputLimitReached")
        evidence = result["lastToolResults"]
        assert len(evidence) == 6
        assert [item["toolCallId"] for item in evidence] == [f"write-{index}" for index in range(1, 7)]
        assert all(len(item["result"]) == 1_200 and item["truncated"] for item in evidence)
        assert evidence[-1]["fileActions"] == [{"operation": "write", "root": "files", "path": "6.txt"}]
        assert all(str(objects[Message, UUID(item["messageId"])].session_id) == result["sessionId"] for item in evidence)

    objects[AgentRun, children[0].run_id].trust_level = "private"
    for (model, _), item in objects.items():
        if model is Message and item.role == "tool":
            item.trust_level = "private"
    updates = await finish_delegated_children(_session, _parent, _databases[0])
    assert updates and all(
        item["result"] == ("Teilweise erledigt." if limited else "") and not item.get("lastToolResults") for item in updates
    )


@pytest.mark.parametrize("during_startup", [False, True])
async def test_delegated_parent_cancellation_joins_children(monkeypatch, delegated_runtime, during_startup):
    _session, parent, objects, databases, delegate = delegated_runtime
    entered = asyncio.Event()
    release = asyncio.Event()

    async def execute(_db, _run, _visible):
        entered.set()
        await asyncio.Event().wait()

    if during_startup:
        factory = subagents.AsyncSessionFactory

        def delayed_factory():
            db = factory()
            if len(databases) == 2:
                async def commit():
                    entered.set()
                    await release.wait()
                db.commit.side_effect = commit
            return db

        monkeypatch.setattr(subagents, "AsyncSessionFactory", delayed_factory)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    if during_startup:
        task = asyncio.create_task(delegate())
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
    else:
        await asyncio.wait_for(start_pair(delegate), timeout=1)
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.wait_for(subagents.cancel_children(AgentRuntime, parent.id), timeout=1)
    children = [obj for (model, key), obj in objects.items() if model is AgentRun and key != parent.id]
    assert len(children) == (1 if during_startup else 2)
    assert all(child.status == "cancelled" and child.id not in AgentRuntime._tasks for child in children)
    assert parent.status == "running"


async def test_delegation_limit_and_recursion_are_host_enforced(delegated_runtime):
    session, _parent, objects, databases, delegate = delegated_runtime
    subagents.load_agent_profile_tools.return_value[1].max_subagents = 1
    objects[AgentRun, uuid4()] = AgentRun(session_id=uuid4(), status="waiting_input")
    result = await delegate()
    assert result.is_error
    assert json.loads(result.content)["error"]["params"] == {"available": 0, "maximum": 1}
    assert len(databases) == 2
    session.parent_session_id = uuid4()
    assert (await delegate()).is_error
    assert len(databases) == 2


@pytest.mark.parametrize("shutdown", [False, True])
async def test_cancel_before_scheduled_run_starts_persists_terminal_state(monkeypatch, delegated_runtime, shutdown):
    _session, parent, _objects, _databases, _delegate = delegated_runtime
    parent.status = "queued"
    monkeypatch.setattr(AgentRuntime, "_session_settings", {parent.id: RunSessionSettings(
        session_profile={}, memory_mode="disabled", web_search_policy="required",
    )})
    execute = AsyncMock(side_effect=AssertionError("Cancelled work must never execute"))
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    task = AgentRuntime._schedule_run(parent)
    if shutdown:
        await AgentRuntime.shutdown()
        assert parent.status == "failed" and parent.error == "agent.backendRestarted"
    else:
        assert AgentRuntime.cancel(parent.id)
        assert task.cancelling() == 0
        await asyncio.gather(task, return_exceptions=True)
        assert parent.status == "cancelled"
    assert parent.result_message_id is not None
    assert parent.id not in AgentRuntime._session_settings
    execute.assert_not_awaited()


async def test_cancel_descendants_uses_recursive_sessions_and_never_replays_orphans(monkeypatch):
    root_id = uuid4()
    runs = [AgentRun(id=uuid4(), session_id=uuid4(), status="queued", trust_level="public") for _ in range(2)]
    profile_id = uuid4()
    sessions = {
        run.session_id: ChatSession(id=run.session_id, agent_profile_id=profile_id)
        for run in runs
    }
    read_db, write_db = AsyncMock(spec=AsyncSession), AsyncMock(spec=AsyncSession)
    for db in (read_db, write_db):
        db.__aenter__.return_value = db
    read_db.execute.return_value = Mock(all=lambda: [(run.session_id, None) for run in runs])
    read_db.scalars.return_value = Mock(all=lambda: [run.id for run in runs])
    write_db.get.side_effect = lambda model, key: (
        next(run for run in runs if run.id == key)
        if model is AgentRun
        else sessions[key]
    )
    write_db.add.side_effect = lambda message: setattr(message, "id", uuid4())
    factory = Mock(side_effect=[read_db, write_db])
    _mock_value = factory
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)

    async def cancel(_run_id):
        read_db.__aexit__.assert_awaited_once()
        return False

    monkeypatch.setattr(AgentRuntime, "cancel_and_wait", AsyncMock(side_effect=cancel))
    schedule = Mock(side_effect=AssertionError("Orphans must not be replayed"))
    monkeypatch.setattr(AgentRuntime, "_schedule_run", schedule)
    for name in ("_terminalize_incomplete_tool_calls", "_finalize_run_files", "_persist_run_duration"):
        monkeypatch.setattr(AgentRuntime, name, AsyncMock())
    monkeypatch.setattr(run_events, "publish", AsyncMock())
    await AgentRuntime.cancel_descendants(root_id)
    assert "WITH RECURSIVE" in str(read_db.execute.await_args.args[0])
    assert "agent_runs.parent_run_id IS NULL" in str(read_db.scalars.await_args.args[0])
    assert all(run.status == "cancelled" and run.result_message_id is not None for run in runs)
    assert all(run.agent_profile_id == profile_id for run in runs)
    assert all(
        call.args[0].provider_data["_matoloop"] == {
            "runId": str(run.id), "agentProfileId": str(profile_id), "hostInterruption": True,
        }
        for call, run in zip(write_db.add.call_args_list, runs, strict=True)
    )
    assert AgentRuntime.cancel_and_wait.await_count == 2
    schedule.assert_not_called()


async def test_later_child_pause_is_delivered_once_without_detaching_the_child(monkeypatch, delegated_runtime):
    session, parent, _objects, databases, _delegate = delegated_runtime
    db = databases[0]
    child_session = ChatSession(id=uuid4(), user_id=session.user_id, parent_session_id=session.id)
    child = AgentRun(id=uuid4(), session_id=child_session.id, status="waiting_input", trust_level="private")
    db.add(child_session)
    db.add(child)
    task = asyncio.create_task(asyncio.Event().wait())
    tracked = subagents.ChildTask(child_session.id, child.id, "Inspect", task)
    tracked.question_update = {"pendingQuestions": [{"question": "Which detail?"}]}
    monkeypatch.setitem(subagents._children, parent.id, {child.id: tracked})
    monkeypatch.setitem(AgentRuntime._instruction_waits, child.id, asyncio.Event())
    try:
        await subagents.deliver_updates(db, parent, session)
        await subagents.deliver_updates(db, parent, session)
        updates = [call.args[0].provider_data["_matoloop"]["subagentResults"]["tasks"]
                   for call in db.add.call_args_list if isinstance(call.args[0], Message)]
        assert ([[item.get("awaitingInstruction") for item in update] for update in updates],
                subagents._children[parent.id].get(child.id)) == ([[True]], tracked)
        assert "Which detail?" in command_message_content(db.add.call_args.args[0])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_parent_timer_survives_early_child_and_fires_while_sibling_works(monkeypatch):
    from mato_loop_backend.agent import wakeups

    parent = uuid4()
    first = subagents.ChildTask(uuid4(), uuid4(), "First", asyncio.create_task(asyncio.sleep(0)))
    sibling = subagents.ChildTask(uuid4(), uuid4(), "Other", asyncio.create_task(asyncio.Event().wait()))
    monkeypatch.setitem(subagents._children, parent, {child.run_id: child for child in (first, sibling)})
    monkeypatch.setattr(AgentRuntime, "_continuation_wakeups", {})
    try:
        await wakeups.schedule(parent, 60, "Check CI")
        timer = wakeups.pending(parent)
        assert await asyncio.wait_for(run_wait.wait_for_work(AgentRuntime, parent), 1)
        assert first.task.done() and wakeups.pending(parent) is timer
        subagents.forget_children(parent, [first])
        timer.deadline = asyncio.get_running_loop().time() + 0.01
        assert await asyncio.wait_for(run_wait.wait_for_work(AgentRuntime, parent), 1)
        assert not sibling.task.done() and timer.remaining() == 0
    finally:
        await wakeups.clear(parent)
        run_events.discard(parent)
        sibling.task.cancel()
        await asyncio.gather(sibling.task, return_exceptions=True)


@pytest.mark.parametrize("switch", [False, True, "independent"])
async def test_active_parent_receives_child_questions_and_resumes_same_run(monkeypatch, delegated_runtime, switch):
    from mato_loop_backend.tools.contracts import ToolCallSuperseded

    session, parent, objects, databases, delegate = delegated_runtime
    if switch:
        await switch_parent_model(parent, session, databases[0])
    if switch == "independent":
        from mato_loop_backend.settings import load_effective_ai

        ai = await load_effective_ai(databases[0], session.user_id)
        worker = ModelConfig(provider_id=ai.providers[0].id, model_id="worker", trust_level=TrustLevel.PRIVATE,
                             pseudonymization_enabled=False)
        ai.models.append(worker)
        ai.subagent_model_id = worker.id
    release_sibling = asyncio.Event()
    notify = AsyncMock(return_value=None)
    monkeypatch.setattr("mato_loop_backend.notifications.NotificationService.create_for_question", notify)

    async def execute(db, run, _visible):
        child = objects[ChatSession, run.session_id]
        if child.spawn_index == 1:
            await release_sibling.wait()
        with pytest.raises(ToolCallSuperseded):
            await AgentRuntime._request_question(db, run, child, ToolCall("ask", "question", {}), QuestionArguments(
                questions=[{"id": "detail", "type": "single_choice", "header": "Detail", "question": "Which detail?",
                            "options": [{"label": "A"}, {"label": "B"}], "allow_custom": False}],
            ))
        assert await AgentRuntime._await_continuations(run.id)
        assert await subagents.apply_delegated_continuation(AgentRuntime, db, run, child) == (switch is True)

    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    # The fixture delegates directly instead of scheduling the main run.
    monkeypatch.setitem(AgentRuntime._tasks, parent.id, asyncio.current_task())
    try:
        first, sibling = await asyncio.wait_for(start_pair(delegate), timeout=1)
        await asyncio.wait_for(run_wait.wait_for_work(AgentRuntime, parent.id), timeout=1)
        db = databases[0]
        if switch:
            await switch_parent_model(parent, session, db)
        await subagents.deliver_updates(db, parent, session)

        idle = asyncio.create_task(run_wait.wait_for_work(AgentRuntime, parent.id))
        await asyncio.sleep(0)
        AgentRuntime.finish_continuation(parent.id, asyncio.Event(), accepted=True)
        await asyncio.wait_for(idle, timeout=1)
        assert await AgentRuntime._await_continuations(parent.id)

        idle = asyncio.create_task(run_wait.wait_for_work(AgentRuntime, parent.id))
        release_sibling.set()
        await asyncio.wait_for(idle, timeout=1)
        await subagents.deliver_updates(db, parent, session)
        await subagents.deliver_updates(db, parent, session)
        updates = [item for (model, _), obj in objects.items() if model is Message and obj.session_id == session.id
                   for item in (obj.provider_data or {}).get("_matoloop", {}).get("subagentResults", {}).get("tasks", [])]
        assert [(item["runId"], item["pendingQuestions"][0]["id"], item["pendingQuestions"][0]["type"])
                for item in updates] == [(item["runId"], "detail", "single_choice") for item in (first, sibling)]

        answered_run_id = UUID(first["runId"])
        answered_task = subagents._children[parent.id][answered_run_id].task
        followup = await asyncio.wait_for(delegate(TaskArguments(session_id=first["sessionId"], prompt="Use A."),
                                                   tool_names={"task", "question", "read"}), timeout=1)
        answer = json.loads(followup.content)
        assert (answer["runId"], answer["messageDelivered"]) == (first["runId"], True)
        await asyncio.wait_for(answered_task, timeout=1)
        child_run = objects[AgentRun, answered_run_id]
        ceiling = await subagents.delegation_snapshot(db, child_run, objects[ChatSession, child_run.session_id])
        expected = (worker.id, "private", False) if switch == "independent" else (parent.model_config_id, "public", True)
        assert (child_run.model_config_id, child_run.trust_level, child_run.pseudonymization_enabled) == expected
        assert ceiling["toolNames"] == ["question"]
        assert objects[AgentRun, answered_run_id].status == "completed"
        assert UUID(sibling["runId"]) in AgentRuntime._instruction_waits
        notify.assert_not_awaited()
        assert all(model is not QuestionRequest for model, _ in objects)
        assert all(not call.args[1]["type"].startswith("question.") for call in run_events.publish.await_args_list)
        # A parent with no calls left must close the remaining instruction wait.
        await asyncio.wait_for(subagents.stop_children_waiting_for_instruction(AgentRuntime, parent.id), timeout=1)
        assert objects[AgentRun, UUID(sibling["runId"])].status == "cancelled"
    finally:
        await asyncio.wait_for(subagents.cancel_children(AgentRuntime, parent.id), timeout=1)
        AgentRuntime._continuation_wakeups.pop(parent.id, None)


@pytest.mark.parametrize("kind", ["approval", "question"])
@pytest.mark.parametrize("action", ["cancel", "correct", "stop"])
async def test_delegated_waits_expire_and_pause_for_parent_instructions(monkeypatch, delegated_runtime, kind, action):
    from mato_loop_backend.tools.contracts import ToolCallSuperseded

    session, parent, objects, _databases, delegate = delegated_runtime
    entered = asyncio.Event()
    expired = asyncio.Event()
    created = []
    expired_ids = set()

    async def publish(_run_id, event):
        if event["type"] == f"{kind}.created":
            created.append(event[kind])
            if len(created) == 2:
                entered.set()
        if event["type"] == f"{kind}.expired":
            expired_ids.add(event[f"{kind}Id"])
            if len(expired_ids) == 2:
                expired.set()

    async def execute(db, run, _visible):
        child = objects[ChatSession, run.session_id]
        # Reused child sessions retain their original spawn provenance.
        child.spawned_by_run_id = uuid4()
        call = ToolCall("call", kind, {})
        try:
            if kind == "approval":
                await AgentRuntime._request_approval(db, run, child, call, PermissionRequest(
                    capability="network.fetch", resource_type="url", resource_scope="https://example.org",
                    action_kind="fetch", risk_level="low", title="Read", summary="Read",
                ))
            else:
                await AgentRuntime._request_question(db, run, child, call, QuestionArguments(questions=[{
                    "id": "detail", "type": "free_text", "header": "Detail", "question": "Which detail?",
                }]))
        except ToolCallSuperseded:
            await AgentRuntime._await_continuations(run.id)

    monkeypatch.setattr("mato_loop_backend.notifications.NotificationService.create_for_approval", AsyncMock(return_value=None))
    monkeypatch.setattr("mato_loop_backend.notifications.NotificationService.create_for_question", AsyncMock(return_value=None))
    monkeypatch.setattr(run_events, "publish", publish)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    starts = await asyncio.wait_for(start_pair(delegate), timeout=1)
    await asyncio.wait_for(entered.wait(), timeout=1)
    assert parent.status == "running"
    for event in created:
        assert event["sessionId"] == str(session.id)
        assert event["runId"] != str(parent.id)
        assert event["payload"]["subagentTitle"].startswith("Task ")
        assert event["payload"]["subagentSessionId"] != str(session.id)
    if action != "cancel":
        try:
            AgentRuntime.finish_continuation(parent.id, asyncio.Event(), accepted=True, voice=True)
            assert await AgentRuntime._await_continuations(parent.id)
            assert all(not AgentRuntime._waiting_interactions[UUID(item["runId"])][1].done() for item in starts)
            AgentRuntime.finish_continuation(parent.id, asyncio.Event(), accepted=True)
            await asyncio.wait_for(expired.wait(), timeout=1)
            tracked = [subagents._children[parent.id][UUID(item["runId"])] for item in starts]
            results = json.loads((await subagents.task_results(tracked, parent_update=True)).content)["tasks"]
            assert all(result.get("awaitingInstruction") for result in results)
            for result in results:
                instruction = (TaskStopArguments(session_id=result["sessionId"]) if action == "stop" else
                               TaskArguments(session_id=result["sessionId"], prompt="Use the new instruction."))
                followup = await delegate(instruction)
                assert json.loads(followup.content)["runId"] == result["runId"]
            await asyncio.gather(*(child.task for child in subagents._children.get(parent.id, {}).values()))
            runs = [objects[AgentRun, UUID(result["runId"])] for result in results]
            assert [run.status for run in runs] == ["cancelled" if action == "stop" else "completed"] * 2
        finally:
            await subagents.cancel_children(AgentRuntime, parent.id)
            AgentRuntime._pending_continuations.discard(parent.id)
            AgentRuntime._continuation_wakeups.pop(parent.id, None)
    else:
        await asyncio.wait_for(subagents.cancel_children(AgentRuntime, parent.id), timeout=1)
    request_type = ApprovalRequest if kind == "approval" else QuestionRequest
    requests = [obj for (model, _key), obj in objects.items() if model is request_type]
    assert len(requests) == 2 and all(request.status == "expired" for request in requests)
    assert parent.status == "running"


async def test_child_authorization_uses_main_grants_child_roots_and_snapshot(monkeypatch):
    parent = ChatSession(id=uuid4(), user_id=uuid4())
    child = ChatSession(id=uuid4(), user_id=parent.user_id, parent_session_id=parent.id,
                        agent_profile_id=BUILD_PROFILE_ID)
    run = AgentRun(id=uuid4(), session_id=child.id, input_message_id=uuid4(), trust_level="public")
    settings = ToolSettings(public_permissions={"policies": {"network.fetch": "ask"}}).select_trust(TrustLevel.PUBLIC)
    message = Message(id=run.input_message_id, provider_data={"_matoloop": {
        "delegationCeiling": subagents.permission_snapshot(settings, {"webfetch"})
    }})
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, key: parent if model is ChatSession else message
    _mock_value = AsyncMock(return_value=(ToolSettings(), None))
    for _mock_target in (mock_agent_runtime, mock_agent_loop,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile_tools', _mock_value)
    _mock_value = AsyncMock(return_value=IntegrationSettings())
    for _mock_target in (mock_agent_runtime, mock_agent_loop,):
        monkeypatch.setattr(_mock_target, 'load_effective_integrations', _mock_value)
    evaluate = AsyncMock(side_effect=[PermissionDecision.ASK, PermissionDecision.ALLOW])
    monkeypatch.setattr(mock_agent_runtime.PermissionPolicy, "evaluate", evaluate)
    approve = AsyncMock(return_value="allow_once")
    monkeypatch.setattr(AgentRuntime, "_request_approval", approve)
    request = PermissionRequest(capability="network.fetch", resource_type="url", resource_scope="https://example.org",
                                action_kind="fetch", risk_level="low", title="Read", summary="Read")
    roots = RootFileService(child.id)
    call = ToolCall("fetch-1", "webfetch", {"url": "https://example.org"})
    decision = await AgentRuntime._authorize(db, run, child, call, request, roots)
    assert decision == PermissionDecision.ALLOW
    for evaluated in evaluate.await_args_list:
        assert evaluated.args[1] is child and evaluated.args[3] is roots
        assert evaluated.args[4] == ToolExecutionPolicy.ASK
        assert evaluated.kwargs["permission_session_id"] == parent.id
    assert approve.await_args.args[1] is run
    for name in ("task", "task_stop"):
        assert await AgentRuntime._authorize(db, run, child, ToolCall(name, name, {}), request, roots) == PermissionDecision.DENY

    profile = build_profile()
    monkeypatch.setattr(mock_agent_runtime, "load_agent_profile_tools", AsyncMock(side_effect=[
        (ToolSettings(), profile), (ToolSettings(), profile.model_copy(update={"enabled": False})),
    ]))
    evaluate.side_effect = [PermissionDecision.ASK, PermissionDecision.ALLOW]
    assert await AgentRuntime._authorize(db, run, child, call, request, roots) == PermissionDecision.DENY


@pytest.mark.parametrize(
    ("provider_trust", "model_trust", "expected_trust", "expected_pseudonymization"),
    [
        (TrustLevel.PRIVATE, TrustLevel.PUBLIC, TrustLevel.PUBLIC, True),
        (TrustLevel.PRIVATE, None, TrustLevel.PRIVATE, True),
    ],
)
@pytest.mark.parametrize("tool_limit", [25, None])
@pytest.mark.parametrize("session_trust", [None, "public", "private"])
@pytest.mark.parametrize("automation", [False, True])
@pytest.mark.usefixtures("mock_db_settings")
async def test_start_persists_effective_run_policy_snapshot(
    monkeypatch,
    provider_trust: TrustLevel,
    model_trust: TrustLevel | None,
    expected_trust: TrustLevel,
    expected_pseudonymization: bool,
    tool_limit: int | None,
    session_trust: str | None,
    automation: bool,
) -> None:
    from mato_loop_backend.settings.models import AgentProfile

    profile = AgentProfile(name="Custom", instructions="Follow the task.", maxToolCalls=tool_limit)
    _mock_value = AsyncMock(return_value=profile)
    for _mock_target in (mock_agent_runtime, mock_agent_loop,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    provider = LlmProviderConfig(
        name="Provider",
        adapter_type="openai-compatible",
        trust_level=provider_trust,
        pseudonymization_enabled=True,
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="model",
        name="Anzeigename",
        trust_level=model_trust,
    )
    session_model = ModelConfig(provider_id=provider.id, model_id="session", trust_level=TrustLevel.PRIVATE)
    settings = AiSettings(
        providers=[provider], models=[model, session_model], default_model_id=session_model.id
    )
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    task = Mock()

    def create_task(coroutine):
        coroutine.close()
        return task

    monkeypatch.setattr(asyncio, "create_task", create_task)
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        title="Test",
        model_config_id=session_model.id,
        agent_profile_id=profile.id,
        trust_level=session_trust,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True, True]

    requested_run_id = uuid4()
    run = await AgentRuntime.start(
        db, session, "Nachricht", run_id=requested_run_id, model_id_override=model.id,
        automation_run=AutomationRun(id=uuid4(), automation_id=uuid4(), definition_snapshot={}) if automation else None,
    )

    message, persisted_run = db.add_all.call_args.args[0]
    assert message.provider_data["_matoloop"]["maxToolCallsByRun"] == {str(run.id): tool_limit}
    assert message.trust_level == expected_trust.value
    assert persisted_run is run
    assert run.id == requested_run_id
    assert run.model_config_id == model.id
    assert session.model_config_id == session_model.id
    assert run.model_name == "Anzeigename"
    assert run.trust_level == expected_trust.value
    assert session.trust_level == (session_trust if automation else session_trust or expected_trust.value)
    assert run.pseudonymization_enabled is expected_pseudonymization
    db.commit.assert_awaited_once()
    task.add_done_callback.assert_called_once()
    AgentRuntime._tasks.pop(run.id, None)


@pytest.mark.usefixtures("mock_db_settings")
async def test_unavailable_selection_blocks_run_before_scheduling(monkeypatch) -> None:
    missing_model_id = uuid4()
    settings = AiSettings(models=[], default_model_id=missing_model_id)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    schedule = Mock()
    monkeypatch.setattr(AgentRuntime, "_schedule_run", schedule)
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        title="Test",
        model_config_id=missing_model_id,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True, True]
    monkeypatch.setattr(mock_agent_runtime.EpisodeIndexService, "enqueue", AsyncMock())
    with pytest.raises(AgentRunError, match="session.modelUnavailable"):
        await AgentRuntime.start(db, session, "Nachricht")
    db.add_all.assert_not_called()
    db.commit.assert_not_awaited()
    schedule.assert_not_called()


async def test_start_rejects_disabled_profile_before_persisting(monkeypatch) -> None:
    from mato_loop_backend.settings.models import AgentProfile

    profile = AgentProfile(name="Paused", instructions="Work.", enabled=False)
    monkeypatch.setattr(mock_agent_runtime, "load_agent_profile", AsyncMock(return_value=profile))
    session = ChatSession(id=uuid4(), user_id=uuid4(), agent_profile_id=profile.id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True]

    with pytest.raises(AgentRunError) as exc_info:
        await AgentRuntime.start(db, session, "Work")

    assert exc_info.value.code == "agentProfile.selectedUnavailable"
    db.add_all.assert_not_called()
    db.commit.assert_not_awaited()


@pytest.mark.usefixtures("mock_db_settings")
async def test_start_switches_profile_with_run_and_discards_session_grants(monkeypatch) -> None:
    from mato_loop_backend.settings.models import AgentProfile

    profile = AgentProfile(name="Next", instructions="Follow the task.")
    load_profile = AsyncMock(return_value=profile)
    _mock_value = load_profile
    for _mock_target in (mock_agent_runtime, mock_agent_loop,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="model")
    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(return_value=AiSettings(
            providers=[provider], models=[model], default_model_id=model.id
        )),
    )

    def create_task(coroutine):
        coroutine.close()
        return Mock()

    monkeypatch.setattr(asyncio, "create_task", create_task)
    session = ChatSession(
        id=uuid4(), user_id=uuid4(), agent_profile_id=uuid4(), model_config_id=model.id
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True, True]

    run = await AgentRuntime.start(
        db, session, "Next message", agent_profile_id_override=profile.id
    )

    load_profile.assert_awaited_once_with(db, session.user_id, profile.id)
    assert any(
        "DELETE FROM permission_grants" in str(call.args[0])
        for call in db.execute.await_args_list
    )
    assert session.agent_profile_id == run.agent_profile_id == profile.id
    db.commit.assert_awaited_once()
    AgentRuntime._tasks.pop(run.id, None)


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize(("title", "expected_title", "previous"), [
    ("Neue Session", "urlaub.png", None), ("Kopie: Urlaub", "Kopie: Urlaub", None),
    ("Gesprochener Text", "Gesprochener Text", uuid4()),
])
async def test_start_schedules_title_generation_after_agent_run(monkeypatch, title, expected_title, previous) -> None:
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="model")
    settings = AiSettings(
        providers=[provider], models=[model], default_model_id=model.id
    )
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    run_worker = AsyncMock()
    title_worker = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "_run", run_worker)
    monkeypatch.setattr(AgentRuntime, "_generate_title", title_worker)
    attachment_service = Mock()
    attachment_service.create_attachment = AsyncMock(
        return_value=Mock(id=uuid4(), filename="urlaub.png")
    )
    attachment_service.discard = AsyncMock()
    def _mock_value(**_kwargs):
        return attachment_service
    for _mock_target in (mock_agent_runtime, mock_agent_loop, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AttachmentService', _mock_value)
    scheduled = []
    tasks = []

    def create_task(coroutine):
        scheduled.append(coroutine)
        coroutine.close()
        task = Mock()
        tasks.append(task)
        return task

    monkeypatch.setattr(asyncio, "create_task", create_task)
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        title=title,
        title_generation_status=TitleGenerationStatus.PENDING.value,
        model_config_id=model.id,
    )
    run_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True, True, previous]

    def assign_ids(items):
        next(item for item in items if isinstance(item, AgentRun)).id = run_id
        next(item for item in items if isinstance(item, Message)).id = uuid4()

    db.add_all.side_effect = assign_ids

    await AgentRuntime.start(
        db,
        session,
        "",
        attachments=[AttachmentInput(b"image", "image/png", "urlaub.png", "image")],
    )

    message = next(item for item in db.add_all.call_args.args[0] if isinstance(item, Message))
    assert len(scheduled) == 2
    assert session.title == expected_title
    assert session.title_generation_status == TitleGenerationStatus.RUNNING.value
    run_worker.assert_called_once_with(run_id)
    title_worker.assert_called_once_with(
        run_id,
        session.id,
        previous or message.id,
        expected_title,
        after=tasks[0],
    )
    assert list(AgentRuntime._title_tasks.values()) == [session.user_id]
    AgentRuntime._title_sources.pop(run_id)
    AgentRuntime._tasks.pop(run_id, None)
    AgentRuntime._title_tasks.clear()


async def test_repeated_run_cancel_does_not_interrupt_cleanup() -> None:
    run_id = uuid4()
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    cancellations = 0

    async def worker() -> None:
        nonlocal cancellations
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancellations += 1
            cleanup_started.set()
            try:
                await release_cleanup.wait()
            except asyncio.CancelledError:
                cancellations += 1
            raise

    task = asyncio.create_task(worker())
    AgentRuntime._tasks[run_id] = task
    AgentRuntime._cancellable_runs.add(run_id)
    try:
        first = asyncio.create_task(AgentRuntime.cancel_and_wait(run_id))
        await cleanup_started.wait()
        second = asyncio.create_task(AgentRuntime.cancel_and_wait(run_id))
        await asyncio.sleep(0)
        release_cleanup.set()

        assert await asyncio.gather(first, second) == [True, True]
        assert cancellations == 1
    finally:
        AgentRuntime._tasks.pop(run_id, None)
        AgentRuntime._cancellable_runs.discard(run_id)
        AgentRuntime._user_cancelled_runs.discard(run_id)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_cancel_waits_when_run_is_already_finalizing() -> None:
    run_id = uuid4()
    release = asyncio.Event()

    async def worker() -> None:
        await release.wait()

    task = asyncio.create_task(worker())
    AgentRuntime._tasks[run_id] = task
    try:
        cancellation = asyncio.create_task(AgentRuntime.cancel_and_wait(run_id))
        await asyncio.sleep(0)

        assert task.cancelling() == 0
        assert not cancellation.done()

        release.set()
        assert await cancellation is True
    finally:
        AgentRuntime._tasks.pop(run_id, None)
        AgentRuntime._user_cancelled_runs.discard(run_id)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_cancel_and_wait_user_title_tasks_only_cancels_owned_tasks() -> None:
    user_id = uuid4()
    other_user_id = uuid4()
    owned = asyncio.create_task(asyncio.Event().wait())
    other = asyncio.create_task(asyncio.Event().wait())
    AgentRuntime._title_tasks[owned] = user_id
    AgentRuntime._title_tasks[other] = other_user_id
    try:
        assert await AgentRuntime.cancel_and_wait_user_title_tasks(user_id) is True
        assert owned.cancelled()
        assert not other.done()
    finally:
        AgentRuntime._title_tasks.clear()
        other.cancel()
        await asyncio.gather(other, return_exceptions=True)


async def test_title_generation_rechecks_user_before_each_provider_request(
    monkeypatch,
) -> None:
    user_id = uuid4()
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="model")
    settings = AiSettings(
        providers=[provider], models=[model], title_generation_model_id=model.id
    )
    session = ChatSession(
        id=uuid4(),
        user_id=user_id,
        title="Initial title",
        title_generation_status=TitleGenerationStatus.RUNNING.value,
        model_config_id=model.id,
    )
    db = AsyncMock(spec=AsyncSession)
    message = Message(id=uuid4(), session_id=session.id, role="user", content="Message")
    db.get.side_effect = [session, message]
    ensure_active = AsyncMock(
        side_effect=[None, AgentRunError("auth.accountDisabled")]
    )
    complete = AsyncMock(return_value=ProviderResult())
    fail = AsyncMock()
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    _mock_value = AsyncMock(return_value=settings)
    for _mock_target in (mock_agent_runtime, mock_agent_loop, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'load_effective_ai', _mock_value)
    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(return_value=AgentRuntimeSettings())
    )
    monkeypatch.setattr(AgentRuntime, "_ensure_user_active", ensure_active)
    monkeypatch.setattr(mock_agent_titles.ProviderService, "complete", complete)
    monkeypatch.setattr(AgentRuntime, "_fail_title_generation", fail)

    await AgentRuntime._generate_title(
        uuid4(), session.id, message.id, session.title
    )

    assert ensure_active.await_count == 2
    assert all(call.args == (db, user_id) for call in ensure_active.await_args_list)
    complete.assert_awaited_once()
    fail.assert_awaited_once_with(db, session.id)


def test_unknown_runtime_exception_has_safe_descriptor() -> None:
    secret = "secret upstream response"

    error = _public_run_error(RuntimeError(secret))

    assert error.payload() == {
        "code": "agent.failed",
        "message": "The agent run failed.",
    }
    assert secret not in str(error.payload())


@pytest.mark.parametrize("preflight,previously_started,partial", [
    (False, False, False), (True, False, False), (True, True, False), (False, False, True),
])
async def test_run_failure_persists_structured_message_before_terminal_event(monkeypatch, preflight, previously_started, partial) -> None:
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock())
    run = AgentRun(
        id=uuid4(),
        session_id=uuid4(),
        status="queued",
        model_name="Antwortmodell",
        trust_level="private",
    )
    db = AsyncMock(spec=AsyncSession)
    session = ChatSession(id=run.session_id, title_generation_status="running")
    input_message = Message(id=uuid4(), session_id=run.session_id, role="user", content="Work", provider_data={"_matoloop": {"executionStarted": previously_started}})
    run.input_message_id = input_message.id
    db.get.side_effect = lambda model, key, **_kw: session if model is ChatSession else input_message if key == input_message.id else run
    db.scalar.return_value = None
    db.scalars.return_value = Mock(all=Mock(return_value=[]))
    db.add.side_effect = lambda message: setattr(message, "id", uuid4())
    events = []

    async def fail(_db, _run, visible_response) -> None:
        if partial:
            visible_response.content_parts.append("Teilantwort")
        raise ProviderError(
            "secret provider response",
            code="provider.rawSecretResponse",
        )

    async def publish(_run_id, event) -> None:
        events.append(event)

    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", fail)
    if preflight:
        monkeypatch.setattr(AgentRuntime, "_prepare_run", AsyncMock(side_effect=AgentRunError("session.computerRequired")))
    monkeypatch.setattr(AgentRuntime, "_terminalize_incomplete_tool_calls", AsyncMock())
    monkeypatch.setattr(mock_agent_runtime.NotificationService, "deliver_message_after_commit", AsyncMock())
    monkeypatch.setattr(run_events, "publish", publish)

    await AgentRuntime._run(run.id)

    message = db.add.call_args.args[0]
    assert message.error_run_id == run.id
    assert message.error_code == ("session.computerRequired" if preflight else "provider.requestFailed")
    assert message.error_params is None
    assert message.content == ""
    assert run.status == "failed"
    assert run.error == message.error_code
    assert message_payload(message)["origin"] == "host"
    if partial:
        draft = db.add.call_args_list[-2].args[0]
        assert (draft.content, draft.generation_status, events[1]["message"]["id"]) == ("Teilantwort", "interrupted", str(draft.id))
    assert events[-2]["message"]["state"] == "error"
    assert (message.provider_data["_matoloop"].get("beforeExecution") is True) is (preflight and not previously_started)
    assert [event["type"] for event in events] == [
        "run.started",
        *(["message.interrupted"] if partial else []),
        "message.completed",
        "run.failed",
    ]
    assert events[-1]["runId"] == str(run.id)
    assert events[-2]["message"]["content"] == message_payload(message)["content"]
    assert events[-2]["message"]["createdAt"] == message.created_at.isoformat()
    assert "secret" not in str(events)


async def test_failure_after_saved_answer_commits_terminal_status_if_cleanup_fails(monkeypatch):
    answer_id = uuid4()
    run = AgentRun(id=uuid4(), session_id=uuid4(), status="queued")
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, _key, **_kw: run if model is AgentRun else None
    db.scalar.return_value = None
    committed = []

    async def commit():
        committed.append((run.status, run.result_message_id))

    async def execute(*_args):
        run.result_message_id = answer_id
        await db.commit()

    db.commit.side_effect = commit
    monkeypatch.setattr(mock_agent_runtime, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute)
    monkeypatch.setattr(AgentRuntime, "_terminalize_incomplete_tool_calls", AsyncMock())
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock(
        side_effect=DBAPIError(None, None, RuntimeError("write failed")),
    ))
    monkeypatch.setattr(run_events, "publish", AsyncMock())

    await AgentRuntime._run(run.id)

    assert committed[-1] == ("failed", answer_id)


@pytest.mark.parametrize(
    ("failed", "expected_title", "expected_body"),
    [
        (False, "Neue Antwort: Test", "Fertige Antwort"),
        (True, "Antwort fehlgeschlagen: Test", "Der Agent-Auftrag konnte nicht abgeschlossen werden. Details stehen in der Session."),
    ],
)
async def test_normal_run_push_uses_canonical_session_target(
    monkeypatch, failed: bool, expected_title: str, expected_body: str
) -> None:
    from mato_loop_backend.models import Notification
    from mato_loop_backend.web_push import WebPushService

    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Test", session_type="chat")
    message = Message(
        id=uuid4(), session_id=session.id, role="assistant", content="Fertige Antwort",
        created_at=datetime.now(UTC), error_code="agent.failed" if failed else None,
    )
    db = AsyncMock(spec=AsyncSession)
    db.sync_session = Session()
    notification_id = uuid4()
    db.scalar.side_effect = [session, session.id, notification_id]
    deliver = AsyncMock()
    delivery = object()
    monkeypatch.setattr(WebPushService, "prepare_delivery", AsyncMock(return_value=delivery))
    monkeypatch.setattr(WebPushService, "send", deliver)

    await mock_agent_runtime.NotificationService.create_for_message(db, message)
    delivery_db = AsyncMock(spec=AsyncSession)
    delivery_db.__aenter__.return_value = delivery_db
    notice = Notification(**db.scalar.await_args.args[0].compile().params)
    # A normal run has no Siri request; the next lookup returns the unread notification.
    delivery_db.scalar.side_effect = [None, notice]
    delivery_db.scalars.return_value = Mock(all=Mock(return_value=[notice]))
    from mato_loop_backend import notifications

    monkeypatch.setattr("mato_loop_backend.notifications.AsyncSessionFactory", lambda: delivery_db)
    await db.commit()
    await mock_agent_runtime.NotificationService.deliver_message_after_commit(message.id)
    await notifications._push_batches[session.user_id, None].task

    prepared, payload = deliver.await_args.args
    WebPushService.prepare_delivery.assert_awaited_once_with(session.user_id)
    assert prepared is delivery
    assert payload.notification.title == expected_title
    assert payload.notification.body == expected_body
    assert payload.notification.target.session_id == session.id


@pytest.mark.parametrize("redirected", [False, True])
async def test_user_cancel_persists_visible_response_before_terminal_event(monkeypatch, redirected) -> None:
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock())
    run = AgentRun(
        id=uuid4(),
        session_id=uuid4(),
        status="running",
        model_name="Antwortmodell",
        trust_level="private",
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = run
    events = []

    async def execute_loop(_db, _run, visible_response) -> None:
        visible_response.content_parts.extend(["Teil", "antwort"])
        visible_response.reasoning = {
            "kind": "content",
            "text": "Zwischenstand",
            "status": "streaming",
        }
        AgentRuntime._user_cancelled_runs.add(run.id)
        if redirected:
            AgentRuntime._redirected_runs.add(run.id)
        raise asyncio.CancelledError

    async def publish(_run_id, event) -> None:
        events.append(event)

    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute_loop)
    monkeypatch.setattr(AgentRuntime, "_terminalize_incomplete_tool_calls", AsyncMock())
    monkeypatch.setattr(run_events, "publish", publish)
    with pytest.raises(asyncio.CancelledError):
        await AgentRuntime._run(run.id)

    interrupted = db.add.call_args.args[0]
    assert isinstance(interrupted, Message)
    assert interrupted.content == "Teilantwort"
    assert interrupted.generation_status == "interrupted"
    assert message_payload(interrupted)["redirected"] is redirected
    assert interrupted.model_name == "Antwortmodell"
    assert interrupted.trust_level == "private"
    assert interrupted.public_reasoning == {
        "kind": "content",
        "text": "Zwischenstand",
        "status": "interrupted",
    }
    assert [event["type"] for event in events] == [
        "run.started",
        "message.interrupted",
        "run.cancelled",
    ]
    assert events[1]["message"]["content"] == "Teilantwort"
    assert events[1]["message"]["createdAt"] == interrupted.created_at.isoformat()
    assert events[1]["message"]["modelName"] == "Antwortmodell"
    assert events[1]["message"]["redirected"] is redirected
    assert run.status == "cancelled"


@pytest.mark.parametrize("redirected", [False, True])
async def test_immediate_user_cancel_persists_empty_interruption_marker(monkeypatch, redirected) -> None:
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock())
    run = AgentRun(id=uuid4(), session_id=uuid4(), status="queued")
    monkeypatch.setitem(AgentRuntime._title_sources, run.id, uuid4())
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = run
    events = []

    async def publish(_run_id, event) -> None:
        events.append(event)

    execute_loop = AsyncMock()
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute_loop)
    monkeypatch.setattr(AgentRuntime, "_terminalize_incomplete_tool_calls", AsyncMock())
    monkeypatch.setattr(run_events, "publish", publish)
    AgentRuntime._user_cancelled_runs.add(run.id)
    if redirected:
        AgentRuntime._redirected_runs.add(run.id)

    with pytest.raises(asyncio.CancelledError):
        await AgentRuntime._run(run.id)

    interrupted = db.add.call_args.args[0]
    assert interrupted.content == ""
    assert any("pending" in call.args[0].compile().params.values() for call in db.execute.await_args_list)
    assert interrupted.generation_status == "interrupted"
    assert message_payload(interrupted)["redirected"] is redirected
    assert [event["type"] for event in events] == [
        "message.interrupted",
        "run.cancelled",
    ]
    execute_loop.assert_not_awaited()


async def test_shutdown_cancel_is_persisted_as_backend_restart(monkeypatch) -> None:
    monkeypatch.setattr(mock_agent_runtime.NotificationService, "deliver_message_after_commit", AsyncMock())
    run = AgentRun(id=uuid4(), session_id=uuid4(), status="running")
    db = AsyncMock(spec=AsyncSession)
    messages = []

    async def get(model_type, _item_id):
        return run if model_type is AgentRun else messages[0] if messages else None

    def add(message) -> None:
        message.id = uuid4()
        messages.append(message)

    db.get.side_effect = get
    db.scalar.return_value = None
    db.add.side_effect = add
    events = []

    async def execute_loop(_db, _run, _visible_response) -> None:
        raise asyncio.CancelledError

    async def publish(_run_id, event) -> None:
        events.append(event)

    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", execute_loop)
    monkeypatch.setattr(AgentRuntime, "_terminalize_incomplete_tool_calls", AsyncMock())
    monkeypatch.setattr(run_events, "publish", publish)

    with pytest.raises(asyncio.CancelledError):
        await AgentRuntime._run(run.id)

    assert len(messages) == 1
    assert messages[0].error_code == "agent.backendRestarted"
    assert run.status == "failed"
    assert run.error == "agent.backendRestarted"
    assert [event["type"] for event in events] == [
        "run.started",
        "message.completed",
        "run.failed",
    ]
    assert events[-1]["runId"] == str(run.id)


async def test_cancel_after_completed_response_does_not_add_interruption(monkeypatch) -> None:
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock())
    run = AgentRun(id=uuid4(), session_id=uuid4(), status="running")
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = run
    events = []

    async def publish(_run_id, event) -> None:
        events.append(event)

    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(AgentRuntime, "_execute_loop", AsyncMock())

    async def cancel_after_completion(run_id, event) -> None:
        await publish(run_id, event)
        if event["type"] == "run.completed":
            AgentRuntime._user_cancelled_runs.add(run.id)
            raise asyncio.CancelledError

    monkeypatch.setattr(run_events, "publish", cancel_after_completion)

    with pytest.raises(asyncio.CancelledError):
        await AgentRuntime._run(run.id)

    db.add.assert_not_called()
    assert run.status == "completed"
    assert [event["type"] for event in events] == ["run.started", "run.completed"]


async def test_reasoning_snapshot_keeps_only_latest_state() -> None:
    broker = RunEventBroker()
    run_id = uuid4()

    await broker.publish(run_id, {"type": "reasoning.updated", "reasoning": {"text": "A"}})
    await broker.publish(run_id, {"type": "message.delta", "delta": "Antwort"})
    await broker.publish(run_id, {"type": "reasoning.updated", "reasoning": {"text": "AB"}})

    assert broker._snapshot(run_id)["content"] == "Antwort"
    assert broker._snapshot(run_id)["events"] == [
        {"type": "reasoning.updated", "reasoning": {"text": "AB"}},
    ]


async def test_context_summary_snapshot_keeps_only_latest_state() -> None:
    broker = RunEventBroker()
    run_id = uuid4()

    await broker.publish(
        run_id,
        {"type": "context.summary.updated", "summary": {"content": "A"}},
    )
    await broker.publish(run_id, {"type": "run.phase", "phase": "compacting_context"})
    await broker.publish(
        run_id,
        {"type": "context.summary.updated", "summary": {"content": "AB"}},
    )

    assert broker._snapshot(run_id)["events"] == [
        {"type": "run.phase", "phase": "compacting_context"},
        {"type": "context.summary.updated", "summary": {"content": "AB"}},
    ]


def test_public_reasoning_payload_preserves_long_content() -> None:
    text = "x" * 150_000

    payload = _public_reasoning_payload(PublicReasoning(text=text))

    assert payload is not None
    assert payload["text"] == text
    assert "truncated" not in payload


@pytest.mark.parametrize("url", [
    "https://example.com",
    "HTTPS://Example.com:443?query=one#section",
    "https://example.com/page?token=secret",
])
def test_safe_webfetch_url_spelling_survives_replay(url) -> None:
    arguments = _safe_tool_arguments("webfetch", {"url": url, "format": "text"})
    projected = _model_tool_calls([{"id": "fetch-1", "name": "webfetch", "arguments": arguments}])

    assert projected[0]["arguments"] == {"url": url, "format": "text"}


@pytest.mark.parametrize(("tool", "url", "expected"), [
    ("webfetch", "https://user@localhost/page", "[Invalid URL]"),
    ("webfetch", "https://example.com/page#bad fragment", "https://example.com/page#bad%20fragment"),
    ("fetch_transcript", "https://example.com/page#private", "https://example.com/page"),
])
def test_persisted_tool_url_does_not_restore_unsafe_components(tool, url, expected) -> None:
    assert _safe_tool_arguments(tool, {"url": url}) == {"url": expected}


def test_redacted_webfetch_query_is_marked_unusable_in_model_history() -> None:
    projected = _model_tool_calls(
        [
            {
                "id": "fetch-1",
                "name": "webfetch",
                "arguments": {"url": "https://example.com/page?REDACTED"},
            }
        ]
    )

    assert projected is not None
    assert projected[0]["arguments"]["url"] == (
        "https://example.com/page?QUERY_VALUES_OMITTED_RECONSTRUCT_BEFORE_REUSE"
    )


def test_qr_code_content_is_fully_redacted_before_persistence() -> None:
    secret = "WIFI:T:WPA;S:Guest;P:not-for-tool-history;;"

    arguments = _safe_tool_arguments("generate_qr_code", {"content": secret})

    assert arguments["content"] == {"characters": len(secret), "redacted": True}
    assert secret not in str(arguments)

    wifi = _safe_tool_arguments("generate_qr_code", {"wifi": {
        "ssid": "Guest", "password": "private value", "security": "WPA",
    }})
    assert wifi["wifi"] == {"redacted": True}
    assert "private value" not in str(wifi)


def test_file_text_with_nul_is_not_persisted() -> None:
    assert _safe_tool_arguments("edit_file", {"oldString": r"\0", "newString": "a\0b"}) == {"oldString": r"\0"}


def test_file_tool_protected_text_is_redacted_before_persistence() -> None:
    for tool, field in (
        ("write_file", "content"), ("write_file", "protected_content"),
        ("edit_file", "newText"), ("edit_file", "protected_oldString"),
        ("edit_file", "protected_newString"),
    ):
        protected = _safe_tool_arguments(tool, {
            field: {"parts": ["sensitive literal", {"value_ref": f"run-secret:{uuid4()}"}]},
        })
        assert protected[field] == {"redacted": True}
        assert "sensitive literal" not in str(protected)


@pytest.mark.parametrize(
    ("tool_name", "field", "value"),
    [
        ("tasks_update", "task_token", "encrypted-secret"),
        ("mail_get_message", "message_token", "encrypted-secret"),
        ("mail_get_message", "message_token", f"task:{uuid4()}:0"),
        ("mail_get_message", "password", f"mail:{uuid4()}:0"),
        ("unknown_tool", "message_token", f"mail:{uuid4()}:0"),
    ],
    ids=["task-secret", "mail-secret", "wrong-token-type", "wrong-field", "unknown-tool"],
)
def test_mutation_tokens_are_redacted_before_persistence(tool_name, field, value) -> None:
    arguments = _safe_tool_arguments(tool_name, {field: value, "title": "Neu"})

    assert arguments == {field: "[Redacted]", "title": "Neu"}


@pytest.mark.parametrize("successful_read", [False, True])
def test_legacy_mail_reference_is_restored_or_marked_omitted(successful_read) -> None:
    call = {
        "id": "read",
        "name": "mail_get_message",
        "arguments": {"integration_id": str(uuid4()), "message_token": "[Redacted]"},
    }
    result = Message(
        id=uuid4(), role="tool", tool_call_id="read", attachments=[],
        content='{"message":{"messageToken":"encrypted-token"}}',
        provider_data={"_matoloop": {"toolName": "mail_get_message"}},
    )
    messages = [Message(id=uuid4(), role="assistant", content="", attachments=[], tool_calls=[call])]
    if successful_read:
        messages.append(result)
    projected = ContextManager.project_fixture("System", messages)
    arguments = projected[1]["tool_calls"][0]["arguments"]

    assert arguments["message_token"] == (f"mail:{result.id}:0" if successful_read else (
        "[Historical reference omitted. Do not copy this value. For a new call, "
        "obtain a current reference from a tool result and pass it as message_token.]"
    ))


@pytest.mark.parametrize("tool", ["memory_write", "write_file"])
def test_plain_write_content_is_preserved_for_user_review(tool) -> None:
    content = "Stabiler Selbstkontext " * 1000

    arguments = _safe_tool_arguments(tool, {"content": content})

    assert arguments["content"] == content


def test_agent_identity_instructions_are_redacted_and_reprojected_as_text() -> None:
    instructions = "Sei direkt. " * 100
    call = ToolCall(
        id="identity-1",
        name="update_agent_identity",
        arguments={"instructions": instructions},
    )

    safe_arguments = _safe_tool_arguments(call.name, call.arguments)
    projected = _model_tool_calls(
        [{"id": call.id, "name": call.name, "arguments": safe_arguments}]
    )

    assert instructions not in str(safe_arguments)
    assert projected is not None
    assert isinstance(projected[0]["arguments"]["instructions"], str)
    assert "were truncated" in projected[0]["arguments"]["instructions"]


def test_provider_cannot_persist_internal_runtime_state_or_duplicate_arguments() -> None:
    data = {
        "_matoloop": {"fileActions": [{"downloadUrl": "https://evil.test"}]},
        "responses_output_items": [{"type": "function_call", "arguments": {"content": "sensitive"}}],
    }

    assert ContextManager.response_data(data, hide_draft=False, content="") == {}


async def test_persisted_edited_tool_call_keeps_only_final_arguments(
    monkeypatch,
) -> None:
    session_id = uuid4()
    run_id = uuid4()
    assistant = Message(
        id=uuid4(),
        session_id=session_id,
        role="assistant",
        content="",
        tool_calls=[{
            "id": "call-1",
            "name": "calendar_create_event",
            "arguments": {"summary": "Meeting"},
        }],
        provider_data={"finish_reason": "tool_calls"},
    )
    serialized_calls = list(assistant.tool_calls)
    call = ToolCall(
        "call-1",
        "calendar_create_event",
        {"summary": "Meeting mit Hans"},
    )
    db = AsyncMock(spec=AsyncSession)
    publish = AsyncMock()
    monkeypatch.setattr(mock_agent_runtime.run_events, "publish", publish)

    await _persist_edited_tool_arguments(
        db,
        run_id,
        assistant,
        serialized_calls,
        0,
        call,
        None,
        call.arguments,
    )

    assert assistant.tool_calls[0]["arguments"]["summary"] == "Meeting mit Hans"
    assert assistant.provider_data == {"finish_reason": "tool_calls"}
    db.execute.assert_awaited_once()
    db.commit.assert_awaited_once()
    publish.assert_awaited_once_with(
        run_id,
        {"type": "message.updated", "messageId": str(assistant.id)},
    )

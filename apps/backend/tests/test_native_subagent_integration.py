import asyncio
import json
from collections import Counter
from contextlib import aclosing, asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from runtime_helpers import scripted_provider
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

import mato_loop_backend.agent.runtime as mock_agent_runtime
import mato_loop_backend.agent.summarization as mock_agent_summarization
import mato_loop_backend.agent.titles as mock_agent_titles
import mato_loop_backend.apns as mock_apns
import mato_loop_backend.notifications as mock_notifications
import mato_loop_backend.sessions.message_queue as message_queue
import mato_loop_backend.tools.personal_integrations as personal_integrations
import mato_loop_backend.tools.web as mock_tools_web
import mato_loop_backend.web_push as mock_web_push
from mato_loop_backend.agent import subagents
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.api.errors import register_error_handlers
from mato_loop_backend.api.routes import approvals, sessions
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db import session as db_session
from mato_loop_backend.db.base import Base
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import (
    DirectoryResult,
    ExecutionClient,
    execution_agent_connections,
)
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.group_access import FULL_ACCESS
from mato_loop_backend.integrations.caldav.service import CalDavIntegrationService
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    ExecutionAgent,
    Message,
    Notification,
    Project,
    UserAccount,
)
from mato_loop_backend.models.account import UserGroup
from mato_loop_backend.permissions.decisions import decide_agent_action
from mato_loop_backend.personal_variables import (
    create_personal_variable,
    personal_variable_value,
    update_personal_variable,
)
from mato_loop_backend.providers.base import ProviderResult, ToolCall
from mato_loop_backend.security import require_user
from mato_loop_backend.settings import (
    AiSettings,
    SettingsStore,
    ToolSettings,
    load_agent_profile_tools,
)
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    PLAN_PROFILE_ID,
    LlmProviderConfig,
    ModelConfig,
    ToolExecutionPolicy,
    TrustLevel,
    UserAgentProfilesSettings,
    UserModelDefaultsSettings,
)
from mato_loop_backend.skill_migration import initialize_skill_library
from mato_loop_backend.tools import session_handoff
from mato_loop_backend.tools.arguments import PersonalSettingsArguments
from mato_loop_backend.web.fetch import WebFetchResult


@pytest.fixture
async def native_database(request, tmp_path, monkeypatch):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database with pgvector")
    config = get_runtime_config()
    schema = f"native_subagent_{uuid4().hex}"
    admin = create_async_engine(config.database_url, poolclass=NullPool)
    connect_args = {"server_settings": {"search_path": f"{schema},public"}}
    pooled = getattr(request, 'param', None) == 'pooled'
    engine = (db_session.create_pool(connect_args=connect_args) if pooled else
              create_async_engine(config.database_url, poolclass=NullPool, connect_args=connect_args))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    if pooled:
        views = db_session.create_pool(interactive=True, connect_args=connect_args)
        monkeypatch.setattr(db_session, 'view_engine', views)
        monkeypatch.setattr(db_session, 'AsyncSessionFactory', factory)
    owned_runs = set()
    cleanup_before = set(run_events._cleanup_tasks)
    deliveries_before = set(message_queue._deliveries.values())
    monkeypatch.setattr(config, "data_dir", tmp_path)
    monkeypatch.setattr(config, "embedding_enabled", False)
    monkeypatch.setattr(config, "web_push_enabled", False)
    for module in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles, mock_web_push,
                   mock_apns, mock_notifications, message_queue, subagents):
        monkeypatch.setattr(module, "AsyncSessionFactory", factory)
    async with admin.begin() as db:
        await db.execute(CreateSchema(schema))
    try:
        async with engine.begin() as db:
            assert await db.scalar(text("SELECT current_schema()")) == schema
            # checkfirst would see public tables through search_path and skip isolation.
            await db.run_sync(lambda connection: Base.metadata.create_all(connection, checkfirst=False))
        async with factory() as db:
            db.add(UserGroup(id="user", name="User", permissions=FULL_ACCESS.model_dump(mode="json")))
            await db.flush()
            await initialize_skill_library(db)
            user = UserAccount(username=f"native-{uuid4().hex}", password_hash="test")
            db.add(user)
            await db.flush()
            agent = ExecutionAgent(user_id=user.id, alias="Test computer", home_directory="/workspace")
            db.add(agent)
            await db.flush()
            provider = LlmProviderConfig(name="Scripted", adapter_type="openai-compatible", pseudonymization_enabled=False)
            model = ModelConfig(provider_id=provider.id, model_id="scripted-native")
            await SettingsStore.save(db, AiSettings(providers=[provider], models=[model], default_model_id=model.id))
            await SettingsStore.save(db, ToolSettings(public_permissions={"policies": {"session.read": "ask"}}))
            await db.commit()

        operations = frozenset({"filesystem.resolve", "filesystem.read", "filesystem.glob",
                                "filesystem.grep.extended", "filesystem.write"})
        monkeypatch.setattr(execution_agent_connections, "snapshot", lambda agent_id: operations if agent_id == agent.id else None)

        async def resolve_directory(_client, operation, arguments, _result_model, **_kwargs):
            assert operation == "filesystem.resolve"
            return DirectoryResult(path=arguments["path"])

        monkeypatch.setattr(ExecutionClient, "request", resolve_directory)

        app = FastAPI()
        app.include_router(sessions.router, prefix="/api")
        app.include_router(approvals.router, prefix="/api")
        register_error_handlers(app)

        async def database():
            async with factory() as db:
                yield db

        if not pooled:
            app.dependency_overrides[require_user] = lambda: user
            app.dependency_overrides[get_db_session] = database
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            if pooled:
                from mato_loop_backend.security import create_login_session

                async with factory.begin() as db:
                    token, _ = await create_login_session(db, user)
                client.cookies.set(config.session_cookie_name, token)
            yield SimpleNamespace(factory=factory, user=user, model=model, agent=agent, client=client, app=app, owned_runs=owned_runs)
    finally:
        try:
            # Stop and join only this fixture's runs before dropping its committed data.
            await asyncio.gather(*(AgentRuntime.cancel_and_wait(run_id) for run_id in owned_runs))
            # Run finalization can schedule queue delivery outside the run task.
            cleanup = (set(run_events._cleanup_tasks) - cleanup_before) | (
                set(message_queue._deliveries.values()) - deliveries_before
            )
            for task in cleanup:
                task.cancel()
            await asyncio.gather(*cleanup, return_exceptions=True)
            for run_id in owned_runs:
                run_events._history.pop(run_id, None)
                run_events._checkpoints.pop(run_id, None)
                run_events._subscribers.pop(run_id, None)
                run_events.unregister_subagent(run_id)
        finally:
            if pooled:
                await views.dispose()
            await engine.dispose()
            async with admin.begin() as db:
                await db.execute(DropSchema(schema, cascade=True))
            await admin.dispose()


async def _events(run_id, event_type, count=1, *, content=None):
    found = []
    async with asyncio.timeout(20), aclosing(run_events.subscribe(run_id)) as stream:
        async for event in stream:
            for item in event["events"] if event["type"] == "run.snapshot" else [event]:
                if item["type"] == event_type and (content is None or item["message"]["content"] == content):
                    found.append(item)
                    if len(found) == count:
                        return found
            if event["type"] == "run.failed":
                pytest.fail(f"Run failed before {event_type}: {event}")


@pytest.mark.parametrize("same_profile", [True, False])
async def test_private_project_handoff_starts_despite_inherited_public_model(native_database, monkeypatch, same_profile):
    from mato_loop_backend.settings.session_profiles import CODING_TEMPLATE_ID

    fixture = native_database
    source_id, source_run_id, project_id = uuid4(), uuid4(), uuid4()
    fixture.owned_runs.add(source_run_id)
    calls = Counter()

    async def complete(_db, **kwargs):
        session_id = UUID(kwargs["prompt_cache_key"])
        calls[session_id] += 1
        if session_id == source_id and calls[session_id] == 1:
            return ProviderResult(tool_calls=[ToolCall("find", "search_tools", {"query": "session_handoff"})])
        if session_id == source_id and calls[session_id] == 2:
            return ProviderResult(tool_calls=[ToolCall("handoff", "call_tool", {"name": "session_handoff", "arguments": {
                "project": str(project_id), "mode": "implement" if same_profile else "start",
                "title": "Image editing", "brief": "Investigate image editing.",
                "_reason": "Start the requested project investigation.",
            }})])
        return ProviderResult(content="Done.", finish_reason="stop")

    scripted_provider(monkeypatch, complete)
    monkeypatch.setattr(session_handoff, "AsyncSessionFactory", fixture.factory, raising=False)
    async with fixture.factory() as db:
        private_model = fixture.model.model_copy(update={"id": uuid4(), "trust_level": TrustLevel.PRIVATE})
        ai = await SettingsStore.load(db, AiSettings)
        ai.models.append(private_model)
        await SettingsStore.save(db, ai)
        await SettingsStore.save(db, UserModelDefaultsSettings(default_model_id=fixture.model.id), user_id=fixture.user.id)
        db.add(Project(id=project_id, user_id=fixture.user.id, name="MatoLoop",
                       default_execution_agent_id=fixture.agent.id if same_profile else None,
                       default_current_directory="/workspace" if same_profile else None, git_workspace_mode="local",
                       default_session_template_id=CODING_TEMPLATE_ID if same_profile else None))
        source = ChatSession(id=source_id, user_id=fixture.user.id, title="Source", title_generation_status="skipped",
                             agent_profile_id=BUILD_PROFILE_ID, model_config_id=private_model.id, memory_mode="disabled",
                             preferred_execution_agent_id=fixture.agent.id, current_directory="/workspace")
        db.add(source)
        await db.flush()
        SessionStorage().provision(source_id, user_id=fixture.user.id)
        await AgentRuntime.start(db, source, "Start an investigation in a new MatoLoop project session.", run_id=source_run_id)

    if not same_profile:
        approval = (await _events(source_run_id, "approval.created"))[0]["approval"]
        async with fixture.factory() as db:
            request = await db.get(ApprovalRequest, UUID(approval["id"]))
            notice_id = (await db.scalars(select(Notification.id).where(Notification.approval_id == request.id))).one()
            await decide_agent_action(db, request, "allow_once")
            assert await db.get(Notification, notice_id) is None
    await _events(source_run_id, "run.completed")
    async with fixture.factory() as db:
        result = await db.scalar(select(Message.content).where(Message.session_id == source_id, Message.role == "tool",
                                                                 Message.tool_call_id == "handoff"))
        body = json.loads(result)
        assert "runId" in body, body
        fixture.owned_runs.add(UUID(body["runId"]))
    await _events(UUID(body["runId"]), "run.completed")
    # A completed event can arrive before the run schedules its final queue check.
    await asyncio.gather(*(AgentRuntime.cancel_and_wait(run_id) for run_id in fixture.owned_runs))
    await asyncio.gather(*(task for session_id in (source_id, UUID(body["id"]))
                           if (task := message_queue._deliveries.get(session_id)) is not None))
    async with fixture.factory() as db:
        target = (await db.scalars(select(ChatSession).where(ChatSession.project_id == project_id))).one()
        target_run = await db.get(AgentRun, UUID(body["runId"]))
        assert (body["url"], target_run.session_id, target_run.model_config_id) == (
            f"/chat?session={target.id}", target.id, private_model.id,
        )


async def test_admission_account_lock_allows_first_personal_settings_insert(native_database):
    fixture = native_database
    async with fixture.factory() as admission, fixture.factory() as settings:
        await AgentRuntime._ensure_user_active(admission, fixture.user.id, for_update=True)
        await settings.execute(text("SET LOCAL lock_timeout = '2s'"))
        record = await SettingsStore.save(settings, UserAgentProfilesSettings(), user_id=fixture.user.id)
        assert record.user_id == fixture.user.id


async def test_message_queue_claims_head_after_transient_session_lock(native_database, monkeypatch):
    fixture = native_database
    async with fixture.factory() as writer, fixture.factory() as delivery:
        session = ChatSession(user_id=fixture.user.id, title="Queue contention")
        writer.add(session)
        await writer.flush()
        request_id = uuid4()
        await message_queue.enqueue(writer, session, request_id, {"content": "Next"})
        await writer.commit()
        await writer.scalar(select(ChatSession.id).where(ChatSession.id == session.id).with_for_update())

        async def release_lock(_delay):
            await writer.commit()

        monkeypatch.setattr(message_queue, "asyncio", SimpleNamespace(sleep=release_lock))

        _, entry = await message_queue._lock_queue_head(delivery, session.id, fixture.user.id)

        assert entry is not None and entry.id == request_id


async def test_personal_variable_rename_keeps_concurrent_value(native_database):
    fixture = native_database
    async with fixture.factory() as stale, fixture.factory() as editor:
        variable = await create_personal_variable(
            stale, fixture.user.id, name="OLD", value="old-value", secret=False,
        )
        await stale.commit()
        await update_personal_variable(
            editor, fixture.user.id, variable.id, name="OLD", value="new-value", secret=False,
        )
        await editor.commit()
        renamed = await update_personal_variable(
            stale, fixture.user.id, variable.id, name="NEW", value=None, secret=False,
        )
        await stale.commit()
        assert personal_variable_value(renamed) == "new-value"


async def test_customize_rejects_connection_changed_before_service_save(native_database, monkeypatch):
    fixture = native_database
    async with fixture.factory() as db, fixture.factory() as editor:
        saved = await CalDavIntegrationService.create(
            db, owner_id=fixture.user.id, name="Calendar", enabled=True,
            base_url="https://old.example.com", username="ada", password="password",
        )
        item = saved.instances[0]

        @asynccontextmanager
        async def changed_service_session():
            await CalDavIntegrationService.update(
                editor, item.id, owner_id=fixture.user.id, name=item.name, enabled=True,
                base_url="https://new.example.com", username="ada", password=None,
                expected_instance=item,
            )
            yield editor

        monkeypatch.setattr(personal_integrations, "AsyncSessionFactory", changed_service_session)
        result = await personal_integrations.manage_integrations(
            PersonalSettingsArguments(
                action="update", area="integrations", integration_id=item.id,
                changes={"name": "Renamed calendar"},
            ),
            SimpleNamespace(db=db, session=SimpleNamespace(user_id=fixture.user.id)),
            AsyncMock(return_value=None),
        )
        assert result.metadata["errorCode"] == "integration.changed"


@pytest.mark.parametrize("command_name", ["git-merge", "git_merge"])
async def test_coding_command_does_not_block_other_sessions(native_database, monkeypatch, command_name):
    fixture = native_database
    monkeypatch.setattr(AgentRuntime, "_schedule_run", lambda run: fixture.owned_runs.add(run.id))
    async with fixture.factory() as db:
        agent = ExecutionAgent(user_id=fixture.user.id, alias="Coding", home_directory="/workspace")
        db.add(agent)
        await db.flush()
        owner = ChatSession(user_id=fixture.user.id, title="Publication", agent_profile_id=BUILD_PROFILE_ID,
                            model_config_id=fixture.model.id, preferred_execution_agent_id=agent.id,
                            current_directory="/worktree", memory_mode="disabled")
        other = ChatSession(user_id=fixture.user.id, title="Other task", agent_profile_id=BUILD_PROFILE_ID,
                             model_config_id=fixture.model.id, preferred_execution_agent_id=agent.id,
                             current_directory="/project/src", memory_mode="disabled", title_generation_status="skipped")
        db.add_all([owner, other])
        await db.flush()
        message = Message(session_id=owner.id, role="user", content=f"/{command_name}", provider_data={
            "_matoloop": {"codingCommand": {"name": command_name, "resources": ["/project", "/worktree"]}},
        })
        db.add(message)
        await db.flush()
        run = AgentRun(session_id=owner.id, input_message_id=message.id, status="running",
                       execution_agent_id=agent.id, current_directory_snapshot="/worktree")
        db.add(run)
        await db.commit()
        other_id = other.id
    async with fixture.factory() as db:
        other = await db.get(ChatSession, other_id)
        run = await AgentRuntime.start(db, other, "Continue normal coding.")
        assert run.status == "queued"


@pytest.mark.parametrize("with_project", [False, True], ids=["without-project", "with-project"])
@pytest.mark.parametrize("initial_profile,selected_profile", [(BUILD_PROFILE_ID, PLAN_PROFILE_ID), (PLAN_PROFILE_ID, BUILD_PROFILE_ID)])
async def test_direct_message_during_model_response(native_database, monkeypatch, with_project, initial_profile, selected_profile):
    fixture = native_database
    session_id, run_id, message_id = uuid4(), uuid4(), uuid4()
    fixture.owned_runs.add(run_id)
    started = asyncio.Event()
    requests = []
    next_model = fixture.model.model_copy(update={"id": uuid4(), "model_id": "profile-model", "trust_level": TrustLevel.PUBLIC})

    async def complete(db, **kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            return ProviderResult(tool_calls=[ToolCall("private-note", "message_metadata", {
                "operation": "write", "namespace": "note", "data": {"text": "private-context-sentinel"},
            })], finish_reason="tool_calls")
        if len(requests) == 2:
            assert "private-context-sentinel" in str(kwargs["messages"])
            await kwargs["on_delta"]("Partial answer")
            started.set()
            await asyncio.Future()
        return ProviderResult(content="Updated answer", finish_reason="stop")

    scripted_provider(monkeypatch, complete)
    async with fixture.factory() as db:
        project = None
        ai = await SettingsStore.load(db, AiSettings)
        ai.models[0].trust_level = TrustLevel.PRIVATE
        ai.models.append(next_model)
        await SettingsStore.save(db, ai)
        await SettingsStore.save(db, ToolSettings(private_permissions={"policies": {
            "session.state.write": "auto", "session.read": "auto",
        }}))
        if with_project:
            project = Project(user_id=fixture.user.id, name="Continuation regression")
            db.add(project)
            await db.flush()
        session = ChatSession(
            id=session_id, user_id=fixture.user.id,
            project_id=project.id if project else None,
            title="Direct message regression", title_generation_status="skipped",
            agent_profile_id=initial_profile, model_config_id=fixture.model.id,
            session_profile={"agent_models": {str(selected_profile): {"model_id": str(next_model.id)}}},
            memory_mode="disabled", web_search_policy="available",
            preferred_execution_agent_id=fixture.agent.id, current_directory="/workspace",
        )
        db.add(session)
        await db.flush()
        SessionStorage().provision(session_id, session.project_id)
        await AgentRuntime.start(db, session, "Prepare a PDF.", run_id=run_id)

    await asyncio.wait_for(started.wait(), timeout=20)
    response = await fixture.client.post(
        f"/api/sessions/{session_id}/runs/{run_id}/messages",
        json={"message_id": str(message_id), "content": "Keep the PDF file small.", "agent_profile_id": str(selected_profile)},
    )
    assert response.status_code == 202, response.text
    assert response.json()["runId"] == str(run_id)
    async with asyncio.timeout(20), aclosing(run_events.subscribe(run_id)) as stream:
        async for event in stream:
            if event["type"] in {"run.completed", "run.failed"}:
                break

    async with fixture.factory() as db:
        message = await db.get(Message, message_id)
        assert message.content == "Keep the PDF file small."
        assert message.provider_data["_matoloop"]["continuationRunId"] == str(run_id)
        run = await db.get(AgentRun, run_id)
        assert run.status == "completed", run.error
        assert (await db.get(Message, run.result_message_id)).content == "Updated answer"
        tools, _ = await load_agent_profile_tools(db, fixture.user.id, run.agent_profile_id, TrustLevel(run.trust_level))
        assert tools._agent_permissions.policies["filesystem.write"] == (
            ToolExecutionPolicy.ASK if selected_profile == PLAN_PROFILE_ID else ToolExecutionPolicy.AUTO
        )
    detail = (await fixture.client.get(f"/api/sessions/{session_id}")).json()
    assert [message["agentProfileId"] for message in detail["messages"] if message["role"] == "assistant"] == [str(initial_profile), str(initial_profile), str(selected_profile)]
    assert [request["model"].id for request in requests] == [fixture.model.id, fixture.model.id, next_model.id]
    assert "private-context-sentinel" not in str([item for item in requests[-1]["messages"] if item["role"] == "tool"])
    assert len(requests) == 3
    assert "Keep the PDF file small." in str(requests[-1]["messages"])


async def test_parent_can_answer_correct_and_reuse_a_waiting_child(native_database, monkeypatch):
    fixture = native_database
    parent_id, parent_run_id = uuid4(), uuid4()
    fixture.owned_runs.add(parent_run_id)
    calls = Counter()
    answers = asyncio.Queue()
    release = asyncio.Event()
    child_id = None

    async def complete(db, **kwargs):
        nonlocal child_id
        session_id = UUID(kwargs["prompt_cache_key"])
        calls[session_id] += 1
        turn = calls[session_id]
        if session_id == parent_id:
            messages = str(kwargs["messages"])
            if turn in {1, 4, 7}:
                task = {"description": "Inspect", "prompt": "Read your session."} if turn == 1 else {
                    "session_id": str(child_id),
                    "prompt": "Skip reading; report corrected result." if turn == 4 else "Check again with your previous result.",
                }
                return ProviderResult(tool_calls=[ToolCall(f"delegate-{turn}", "task", task)], finish_reason="tool_calls")
            if turn == 8 and "Follow-up result" not in messages:
                return ProviderResult(content="Waiting for follow-up.", finish_reason="stop")
            if turn == 2:
                return ProviderResult(content="Started the child.", finish_reason="stop")
            text = {3: "Still working.", 5: "Correction delivered.", 6: "Done.", 8: "Follow-up done.", 9: "Follow-up done."}[turn]
            if turn == 6:
                assert "Corrected result" in messages
            if turn >= 8:
                assert "Follow-up result" in messages
            await answers.put(text)
            return ProviderResult(content=text, finish_reason="stop")
        child_id = session_id
        run = await db.scalar(select(AgentRun).where(AgentRun.session_id == session_id)
                              .order_by(AgentRun.created_at.desc()).limit(1))
        fixture.owned_runs.add(run.id)
        if turn == 1:
            return ProviderResult(tool_calls=[ToolCall("read-session", "session_read", {
                "session_id": str(session_id),
            })], finish_reason="tool_calls")
        assert "Task instruction from the parent agent" in str(kwargs["messages"])
        if turn == 2:
            assert "Skip reading" in str(kwargs["messages"])
            await release.wait()
            return ProviderResult(content="Corrected result", finish_reason="stop")
        assert "Corrected result" in str(kwargs["messages"])
        return ProviderResult(content="Follow-up result", finish_reason="stop")

    scripted_provider(monkeypatch, complete)
    async with fixture.factory() as db:
        parent = ChatSession(id=parent_id, user_id=fixture.user.id, title="Interactive delegation",
                             title_generation_status="skipped", agent_profile_id=BUILD_PROFILE_ID,
                             model_config_id=fixture.model.id, memory_mode="disabled",
                             preferred_execution_agent_id=fixture.agent.id, current_directory="/workspace")
        db.add(parent)
        await db.flush()
        SessionStorage().provision(parent_id)
        await AgentRuntime.start(db, parent, "Delegate inspecting your session.", run_id=parent_run_id)
    approval = (await _events(parent_run_id, "approval.created"))[0]["approval"]

    async def send(content):
        response = await fixture.client.post(f"/api/sessions/{parent_id}/runs/{parent_run_id}/messages", json={
            "message_id": str(uuid4()), "content": content,
        })
        assert response.status_code == 202, response.text

    await _events(parent_run_id, "message.completed", content="Started the child.")
    await send("Answer my status question now; leave the child working.")
    assert await asyncio.wait_for(answers.get(), 20) == "Still working."
    async with fixture.factory() as db:
        assert (await db.get(ApprovalRequest, UUID(approval["id"]))).status == "expired"
        assert (await db.get(AgentRun, parent_run_id)).status == "running"
    assert calls[child_id] == 1
    await send("Tell the child to skip reading and report a corrected result.")
    assert await asyncio.wait_for(answers.get(), 20) == "Correction delivered."
    async with fixture.factory() as db:
        assert (await db.get(ApprovalRequest, UUID(approval["id"]))).status == "expired"
    release.set()
    await _events(parent_run_id, "run.completed")
    assert await asyncio.wait_for(answers.get(), 20) == "Done."

    async with fixture.factory() as db:
        parent = await db.get(ChatSession, parent_id)
        next_run = await AgentRuntime.start(db, parent, "Ask the same child to check again.")
        fixture.owned_runs.add(next_run.id)
    await _events(next_run.id, "run.completed")
    assert await asyncio.wait_for(answers.get(), 20) == "Follow-up done."
    async with fixture.factory() as db:
        children = list((await db.scalars(select(ChatSession).where(ChatSession.parent_session_id == parent_id))).all())
        child_runs = list((await db.scalars(select(AgentRun).where(AgentRun.session_id == child_id))).all())
        assert len(children) == 1 and children[0].spawned_by_run_id == parent_run_id
        assert len(child_runs) == 2 and all(run.status == "completed" for run in child_runs)
        records = list((await db.scalars(select(Message).where(Message.session_id == parent_id))).all())
        results = [task["result"] for item in records
                   for task in (item.provider_data or {}).get("_matoloop", {}).get("subagentResults", {}).get("tasks", [])
                   if task["status"] == "completed"]
        assert sorted(results) == ["Corrected result", "Follow-up result"]


async def test_four_parallel_task_calls_fill_and_release_slots(native_database, monkeypatch):
    fixture = native_database
    parent_id, parent_run_id = uuid4(), uuid4()
    fixture.owned_runs.add(parent_run_id)
    started = asyncio.Queue()
    release = asyncio.Event()
    ready = asyncio.Event()
    rejected = asyncio.Event()
    calls = Counter()

    async def complete(db, **kwargs):
        session_id = UUID(kwargs["prompt_cache_key"])
        calls[session_id] += 1
        if session_id != parent_id:
            run = await db.scalar(select(AgentRun).where(AgentRun.session_id == session_id))
            fixture.owned_runs.add(run.id)
            await started.put(session_id)
            await release.wait()
            return ProviderResult(content="Child done", finish_reason="stop")
        turn = calls[session_id]
        if turn == 1:
            tasks = [{"description": f"Task {index}", "prompt": "Wait and report."} for index in range(4)]
        elif release.is_set():
            return ProviderResult(content="All done.", finish_reason="stop")
        elif turn == 2:
            ready.set()
            return ProviderResult(content="All slots occupied.", finish_reason="stop")
        elif turn == 3:
            tasks = [{"description": "Fifth", "prompt": "Do not start."}]
        elif turn == 4:
            result = json.loads([item for item in kwargs["messages"] if item["role"] == "tool"][-1]["content"])
            assert result["error"]["params"] == {"available": 0, "maximum": 4}
            rejected.set()
            return ProviderResult(content="No free slots.", finish_reason="stop")
        else:
            return ProviderResult(content="All done.", finish_reason="stop")
        return ProviderResult(tool_calls=[ToolCall(f"delegate-{turn}-{i}", "task", task) for i, task in enumerate(tasks)],
                              finish_reason="tool_calls")

    scripted_provider(monkeypatch, complete)
    async with fixture.factory() as db:
        parent = ChatSession(id=parent_id, user_id=fixture.user.id, title="Concurrent slots",
                             title_generation_status="skipped", agent_profile_id=BUILD_PROFILE_ID,
                             model_config_id=fixture.model.id, memory_mode="disabled",
                             preferred_execution_agent_id=fixture.agent.id, current_directory="/workspace")
        db.add(parent)
        await db.flush()
        SessionStorage().provision(parent_id)
        await AgentRuntime.start(db, parent, "Start four children.", run_id=parent_run_id)
    for _ in range(4):
        await asyncio.wait_for(started.get(), 20)
    await asyncio.wait_for(ready.wait(), 20)
    response = await fixture.client.post(f"/api/sessions/{parent_id}/runs/{parent_run_id}/messages", json={
        "message_id": str(uuid4()), "content": "Try one more task.",
    })
    assert response.status_code == 202, response.text
    await asyncio.wait_for(rejected.wait(), 20)
    async with fixture.factory() as db:
        child_messages = list((await db.scalars(select(Message).join(ChatSession).where(
            ChatSession.parent_session_id == parent_id, Message.role == "user",
        ))).all())
        assert len(child_messages) == 4 and all(item.content == "Wait and report." for item in child_messages)
    release.set()
    await _events(parent_run_id, "run.completed")
    async with fixture.factory() as db:
        parent = await db.get(ChatSession, parent_id)
        # A new main run gets all four slots back, irrespective of earlier starts.
        calls[parent_id] = 0
        next_run = await AgentRuntime.start(db, parent, "Start four more children.")
        fixture.owned_runs.add(next_run.id)
    await _events(next_run.id, "run.completed")
    async with fixture.factory() as db:
        statuses = list(await db.scalars(select(AgentRun.status).join(
            ChatSession, ChatSession.id == AgentRun.session_id,
        ).where(
            ChatSession.spawned_by_run_id == next_run.id,
        )))
    assert statuses == ["completed"] * 4


@pytest.mark.parametrize("profile_id", [PLAN_PROFILE_ID, BUILD_PROFILE_ID], ids=["plan", "build"])
@pytest.mark.parametrize("cancel", [False, True], ids=["approve", "cancel"])
async def test_native_delegation_pipeline(native_database, monkeypatch, profile_id, cancel):
    fixture = native_database
    parent_id, parent_run_id = uuid4(), uuid4()
    fixture.owned_runs.add(parent_run_id)
    barrier = asyncio.Barrier(2)
    calls = Counter()
    provider_databases = {}

    async def complete(db, **kwargs):
        session_id = UUID(kwargs["prompt_cache_key"])
        session = await db.get(ChatSession, session_id)
        assert session is not None
        calls[session_id] += 1
        schemas = {item["name"] for item in kwargs["tools"]}
        assert kwargs["model"].id == fixture.model.id
        assert kwargs["reasoning_effort"] == "high"
        assert "delegationCeiling" not in str(kwargs["messages"])
        if session_id == parent_id:
            assert {"task", "task_stop"} <= schemas
            if calls[session_id] == 1:
                return ProviderResult(tool_calls=[
                    ToolCall("first", "task", {"description": "First task", "prompt": "Read this child session and report first result."}),
                    ToolCall("second", "task", {"description": "Second task", "prompt": "Report second result independently."}),
                ], finish_reason="tool_calls")
            messages = str(kwargs["messages"])
            text = ("Both delegated tasks completed." if '"result": "first result"' in messages
                    and '"result": "second result"' in messages else "The children are still working.")
            return ProviderResult(content=text, finish_reason="stop")

        assert session.parent_session_id == parent_id
        assert session.memory_mode == "disabled"
        assert not {"task", "task_stop"} & schemas and "session_read" in schemas
        run = await db.scalar(select(AgentRun).where(AgentRun.session_id == session_id))
        fixture.owned_runs.add(run.id)
        if calls[session_id] == 1:
            provider_databases[session_id] = db
            # Neither child can pass until both normal runtimes reach their provider request.
            async with asyncio.timeout(5):
                await barrier.wait()
            if session.spawn_index == 0 or cancel:
                return ProviderResult(tool_calls=[ToolCall("read-own-session", "session_read", {
                    "session_id": str(session_id),
                })], finish_reason="tool_calls")
        if session.spawn_index == 0:
            assert any(item["role"] == "tool" for item in kwargs["messages"])
        return ProviderResult(content="first result" if session.spawn_index == 0 else "second result", finish_reason="stop")

    scripted_provider(monkeypatch, complete)
    async with fixture.factory() as db:
        parent = ChatSession(id=parent_id, user_id=fixture.user.id, title="Native integration",
                             title_generation_status="skipped", agent_profile_id=profile_id,
                             model_config_id=fixture.model.id, memory_mode="disabled",
                             reasoning_effort="high", web_search_policy="available")
        parent.preferred_execution_agent_id = fixture.agent.id
        parent.current_directory = "/workspace"
        db.add(parent)
        await db.flush()
        SessionStorage().provision(parent.id)
        await AgentRuntime.start(db, parent, "Delegate the two independent tasks.", run_id=parent_run_id)

    forwarded = await _events(parent_run_id, "approval.created", count=2 if cancel else 1)
    assert len(provider_databases) == 2
    assert len({id(db) for db in provider_databases.values()}) == 2
    await _events(parent_run_id, "message.completed", content="The children are still working.")
    response = await fixture.client.get(f"/api/sessions/{parent_id}/children")
    assert response.status_code == 200, response.text
    children = sorted(response.json(), key=lambda item: item["spawnIndex"])
    assert len(children) == 2
    child_ids = [UUID(child["id"]) for child in children]
    child_run_ids = [UUID(child["run"]["id"]) for child in children]
    fixture.owned_runs.update(child_run_ids)
    pending_response = await fixture.client.get("/api/approvals/pending")
    assert pending_response.status_code == 200, pending_response.text
    assert {item["id"] for item in pending_response.json()} == {event["approval"]["id"] for event in forwarded}
    assert all(item["sourceSession"]["id"] == str(parent_id) for item in pending_response.json())

    async with fixture.factory() as db:
        assert (await db.get(AgentRun, parent_run_id)).status == "running"
        pending = list((await db.scalars(select(ApprovalRequest).where(ApprovalRequest.status == "pending"))).all())
        assert len(pending) == (2 if cancel else 1)
        for approval in pending:
            assert approval.session_id == parent_id and approval.run_id in child_run_ids
            assert approval.payload["subagentSessionId"] in {str(child_id) for child_id in child_ids}
        for event in forwarded:
            assert event["approval"]["sessionId"] == str(parent_id)
            assert event["approval"]["payload"]["subagentSessionId"] == event["subagentSessionId"]
            assert event["approval"]["payload"]["subagentTitle"] == event["subagentTitle"]

    # The ordinary transcript endpoint works while the child is still waiting for approval.
    live = await fixture.client.get(f"/api/sessions/{child_ids[0]}")
    assert live.status_code == 200, live.text
    assert "delegationCeiling" not in live.text
    assert live.json()["readOnly"] is True
    assert live.json()["activeRun"]["status"] == "waiting_approval"
    assert [item["role"] for item in live.json()["messages"]] == ["user", "assistant"]
    child_events = await _events(child_run_ids[0], "approval.created")
    assert child_events[0]["approval"]["id"] in {event["approval"]["id"] for event in forwarded}
    await _events(parent_run_id, "subagent.updated")

    if cancel:
        assert await AgentRuntime.cancel_and_wait(parent_run_id)
        await _events(parent_run_id, "run.cancelled")
        async with fixture.factory() as db:
            assert list(await db.scalars(select(ApprovalRequest.status).where(
                ApprovalRequest.run_id.in_(child_run_ids)
            ))) == ["expired", "expired"]
        assert all(calls[child_id] == 1 for child_id in child_ids)
    else:
        await _events(child_run_ids[1], "run.completed")
        assert calls[child_ids[1]] == 1 and calls[child_ids[0]] == 1
        async with fixture.factory() as db:
            approval = await db.get(ApprovalRequest, UUID(forwarded[0]["approval"]["id"]))
            result = await decide_agent_action(db, approval, "allow_once")
            assert result == {"status": "approved", "decision": "allow_once"}
        await _events(parent_run_id, "run.completed")
        # The independent child is not restarted when its sibling's permission resolves.
        assert calls[child_ids[0]] == 2 and calls[child_ids[1]] == 1

    async with fixture.factory() as db:
        expected = "cancelled" if cancel else "completed"
        for run_id in [parent_run_id, *child_run_ids]:
            run = await db.get(AgentRun, run_id)
            assert run.status == expected and run.parent_run_id is None
            assert run.result_message_id is not None
            assert run.internal_transcript is None and run.internal_result is None
        approvals = list((await db.scalars(select(ApprovalRequest))).all())
        assert all(item.status == ("expired" if cancel else "approved") for item in approvals)
        if not cancel:
            messages = (await db.scalars(select(Message).where(Message.session_id == parent_id))).all()
            results = [task for message in messages
                       for task in (message.provider_data or {}).get("_matoloop", {}).get("subagentResults", {}).get("tasks", [])]
            assert sorted(item["result"] for item in results) == ["first result", "second result"]
            for item in results:
                run = await db.get(AgentRun, UUID(item["runId"]))
                assert run.session_id == UUID(item["sessionId"])
                assert str(run.result_message_id) == item["resultMessageId"]
            records = list((await db.scalars(select(Message).where(Message.session_id == child_ids[0]).order_by(Message.created_at, Message.id))).all())
            assert [item.role for item in records] == ["user", "assistant", "tool", "assistant"]
            assert records[-1].content == "first result"
    for child_id in child_ids:
        response = await fixture.client.get(f"/api/sessions/{child_id}/messages")
        assert response.status_code == 200 and response.json()["items"]
    assert not any(run_id in run_events._subagents for run_id in child_run_ids)
    assert (await fixture.client.get("/api/approvals/pending")).json() == []


async def test_webfetch_dispatch_cannot_bypass_spawn_ask_after_live_auto(native_database, monkeypatch):
    fixture = native_database
    parent_id, parent_run_id = uuid4(), uuid4()
    fixture.owned_runs.add(parent_run_id)
    calls = Counter()
    network_reads = []

    async def fetch(url, **kwargs):
        await kwargs["authorize_url"](url)
        network_reads.append(url)
        return WebFetchResult(final_url=url, content_type="text/plain", content="Fetched",
                              status_code=200, output_format="text")

    async def complete(db, **kwargs):
        session = await db.get(ChatSession, UUID(kwargs["prompt_cache_key"]))
        calls[session.id] += 1
        if session.id == parent_id:
            if calls[session.id] == 1:
                return ProviderResult(tool_calls=[ToolCall("delegate", "task", {
                    "description": "Fetch", "prompt": "Fetch the requested page.",
                })], finish_reason="tool_calls")
            return ProviderResult(content="The child reported the denied fetch.", finish_reason="stop")
        child_run = await db.scalar(select(AgentRun).where(AgentRun.session_id == session.id))
        fixture.owned_runs.add(child_run.id)
        if calls[session.id] == 1:
            assert "webfetch" in {schema["name"] for schema in kwargs["tools"]}
            live = await SettingsStore.load(db, ToolSettings)
            live.public_permissions.policies["network.fetch"] = ToolExecutionPolicy.AUTO
            await SettingsStore.save(db, live)
            await db.commit()
            return ProviderResult(tool_calls=[ToolCall("fetch", "webfetch", {
                "url": "https://example.test/page",
            })], finish_reason="tool_calls")
        return ProviderResult(content="No fetch performed.", finish_reason="stop")

    scripted_provider(monkeypatch, complete)
    monkeypatch.setattr(mock_tools_web, 'fetch_web', fetch)
    async with fixture.factory() as db:
        await SettingsStore.save(db, ToolSettings(public_permissions={"policies": {"network.fetch": "ask"}}))
        parent = ChatSession(id=parent_id, user_id=fixture.user.id, title="Ceiling regression",
                             title_generation_status="skipped", agent_profile_id=BUILD_PROFILE_ID,
                             model_config_id=fixture.model.id, memory_mode="disabled")
        parent.preferred_execution_agent_id = fixture.agent.id
        parent.current_directory = "/workspace"
        db.add(parent)
        await db.flush()
        SessionStorage().provision(parent_id)
        await AgentRuntime.start(db, parent, "Delegate fetching the page.", run_id=parent_run_id)
    forwarded = (await _events(parent_run_id, "approval.created"))[0]
    assert network_reads == []
    async with fixture.factory() as db:
        assert (await SettingsStore.load(db, ToolSettings)).public_permissions.policies["network.fetch"] == ToolExecutionPolicy.AUTO
        approval = await db.get(ApprovalRequest, UUID(forwarded["approval"]["id"]))
        assert approval.session_id == parent_id and approval.capability == "network.fetch"
        assert (await db.get(AgentRun, approval.run_id)).status == "waiting_approval"
        await decide_agent_action(db, approval, "deny")
    await _events(parent_run_id, "run.completed")
    assert network_reads == []

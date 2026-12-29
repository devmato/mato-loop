import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, WebSocket
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mato_loop_backend.agent import memory_context, runtime
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.repository_instructions import repository_rules
from mato_loop_backend.agent.todos import session_todos
from mato_loop_backend.api import workspace_service
from mato_loop_backend.api.routes import sessions as session_routes
from mato_loop_backend.api.routes import workspace
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db import session as db_session
from mato_loop_backend.execution.client import ExecutionClient, ProcessResult, ShellInspectResult
from mato_loop_backend.execution.manager import ExecutionAgentConnectionManager
from mato_loop_backend.execution.protocol import (
    PROTOCOL_VERSION,
    HelloMessage,
    RequestMessage,
    ResponseMessage,
)
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.integrations.browser.adapter import _ensure_browser
from mato_loop_backend.memory.policy import EffectiveMemory
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ContextSummary,
    ExecutionAgent,
    Message,
    UserAccount,
)
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.security import create_login_session
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings, MemorySettings
from mato_loop_backend.settings.models import (
    IntegrationSettings,
    LlmProviderConfig,
    ModelConfig,
    TrustLevel,
    plan_profile,
)
from mato_loop_backend.tools import computer
from mato_loop_backend.tools.arguments import ShellRunArguments
from mato_loop_backend.tools.context import ToolContext


@pytest.fixture
async def one_connection(request):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires migrated development PostgreSQL")
    engine = create_async_engine(get_runtime_config().database_url, pool_size=1, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    owner_id, session_id, agent_id = uuid4(), uuid4(), uuid4()
    try:
        async with sessions.begin() as db:
            db.add(UserAccount(id=owner_id, username=f"pool-test-{owner_id}"))
            await db.flush()
            db.add_all([ChatSession(id=session_id, user_id=owner_id, title="Pool test"),
                        ExecutionAgent(id=agent_id, user_id=owner_id, alias="Pool test")])
        yield sessions, owner_id, session_id, agent_id
    finally:
        try:
            async with sessions.begin() as db:
                await db.execute(delete(UserAccount).where(UserAccount.id == owner_id))
        finally:
            await engine.dispose()


async def test_checkpoint_window_survives_append_but_not_an_archive_edit(one_connection):
    sessions, _, session_id, _ = one_connection
    start = datetime(2026, 1, 1, tzinfo=UTC)
    run = AgentRun(id=uuid4(), input_message_id=uuid4())
    async with sessions.begin() as db:
        user = Message(id=run.input_message_id, session_id=session_id, role="user", content="Search", created_at=start)
        earlier = Message(session_id=session_id, role="assistant", content="Earlier", created_at=start + timedelta(seconds=1))
        calls = Message(session_id=session_id, role="assistant", created_at=start + timedelta(seconds=2),
                        tool_calls=[{"id": key, "name": "todo_write", "arguments": {}} for key in ("saved", "error")])
        saved = Message(session_id=session_id, role="tool", tool_call_id="saved", created_at=start + timedelta(seconds=3),
                        provider_data={"_matoloop": {"toolName": "todo_write"}},
                        content='{"todos":[{"content":"Verify","status":"pending"}]}')
        end = Message(session_id=session_id, role="tool", tool_call_id="error", created_at=start + timedelta(seconds=4),
                      provider_data={"_matoloop": {"toolName": "todo_write", "errorCode": "tool.invalidArguments"}})
        db.add_all([user, earlier, calls, saved, end])
        await db.flush()
        summary = ContextSummary(session_id=session_id, covered_through_message_id=end.id, content="Summary", estimated_tokens=1)
        db.add(summary)
    other = create_async_engine(get_runtime_config().database_url)
    try:
        async with other.begin() as writer:
            await writer.execute(delete(Message).where(Message.id == earlier.id))
            async with sessions.begin() as db:
                await ContextManager.index_checkpoint(db, summary)
                assert await db.scalar(select(ContextSummary.history_dependencies).where(ContextSummary.id == summary.id)) is None
            await writer.rollback()
    finally:
        await other.dispose()
    async with sessions.begin() as db:
        await ContextManager.index_checkpoint(db, summary)
    async with sessions.begin() as db:
        appended = Message(session_id=session_id, role="assistant", content="Continue", created_at=start + timedelta(seconds=5))
        db.add(appended)
    async with sessions.begin() as db:
        rows = await runtime.AgentRuntime._records(db, session_id, for_context=True)
        history, _ = await ContextManager.turn_history(db, await db.get(ChatSession, session_id), run, rows, delegated=False)
        assert history.omitted_count == 2 and [row.id for row in history.active] == [appended.id]
        assert session_todos(history.covered) == [{"content": "Verify", "status": "pending"}]
        await db.execute(delete(Message).where(Message.id == earlier.id))
    async with sessions() as db:
        assert await db.scalar(select(ContextSummary.history_dependencies).where(ContextSummary.id == summary.id)) is None


@pytest.mark.parametrize("path", ["shell", "git", "embedding", "repository", "browser-open", "browser-existing"])
async def test_external_wait_leaves_connection_for_session_query(one_connection, monkeypatch, path):
    sessions, owner_id, session_id, agent_id = one_connection
    entered, finish = asyncio.Event(), asyncio.Event()
    prompt = "Explain indexing for session history."

    async def hold():
        entered.set()
        await finish.wait()

    async def agent_request(_agent_id, operation, _arguments, **_kwargs):
        if operation == "filesystem.stat":
            await hold()
            return ResponseMessage(type="response", id=uuid4(), ok=False, error={"code": "file.pathNotFound"})
        if operation == "shell.inspect":
            result = ShellInspectResult(
                required_categories=["read"], classification="read", analysis_complete=True,
                read_only=True, targets=[], commands=[], inspection_revision="a" * 64,
            ).model_dump(mode="json", by_alias=True)
        else:
            await hold()
            result = {"repository": "/repo", "files": [], "truncated": False} if operation == "git.changes" else (
                ProcessResult(exit_code=0, timed_out=False, duration_ms=1, stdout_bytes=0, stderr_bytes=0,
                              stdout_truncated=False, stderr_truncated=False).model_dump(mode="json", by_alias=True)
            )
        return ResponseMessage(type="response", id=uuid4(), ok=True, result=result)

    async def embed(_text):
        await hold()
        return None

    monkeypatch.setattr(workspace_service.execution_agent_connections, "request", agent_request)
    monkeypatch.setattr(workspace_service.execution_agent_connections, "snapshot", lambda _: frozenset({"git.changes"}))
    monkeypatch.setattr(workspace_service.execution_agent_connections, "system_info", lambda _: None)
    monkeypatch.setattr(memory_context.embedding_client, "embed_query", embed)
    monkeypatch.setattr(memory_context.MemoryRetrievalService, "retrieve", AsyncMock(return_value=SimpleNamespace(items=[])))

    async def do_work():
        async with sessions() as db:
            user = await db.get(UserAccount, owner_id)
            if path == "git":
                await workspace.get_git_changes(user, db, session_id, agent_id, "/repo")
                return
            session = await db.get(ChatSession, session_id)
            if path == "embedding":
                await memory_context.prepare_memory_context(
                    db, session, await ContextManager.history(db, session.id, [Message(role="user", content=prompt)]),
                    model=ModelConfig(provider_id=uuid4(), model_id="test"),
                    trust_level=TrustLevel.PUBLIC, memory_state=EffectiveMemory(True, False, False),
                    settings=MemorySettings(automatic_session_snippet_limit=0, recent_session_snippet_limit=0,
                                            session_summaries_enabled=False),
                    runtime_settings=AgentRuntimeSettings(), excluded_content_hashes=frozenset(),
                    embedding_enabled=lambda: True,
                )
                return

            async def authorize(_request, **_kwargs):
                await db.scalar(select(ChatSession.id).where(ChatSession.id == session_id))
                return PermissionDecision.ALLOW

            if path == "repository":
                client = ExecutionClient(agent_id, frozenset({"filesystem.stat", "filesystem.read"}), "/repo")
                await repository_rules(client, [], authorize, before_remote_io=db.commit)
                return

            if path in {"browser-open", "browser-existing"}:
                from mato_loop_backend.execution import browsers

                async def check_access():
                    # The coordinator's live authorization takes its own DB session.
                    async with sessions() as live_db:
                        assert await live_db.get(ChatSession, session_id) is not None
                    await hold()

                integration_id = uuid4()
                connection = SimpleNamespace(
                    check_access=check_access, integration_id=integration_id, agent_id=agent_id,
                    owner_id=owner_id, session_id=session_id, closed=False, model_available=True,
                )
                current = connection if path == "browser-existing" else None

                async def open_browser(*_args, **_kwargs):
                    nonlocal current
                    await check_access()
                    current = connection
                    return connection

                monkeypatch.setattr(browsers, "browser_coordinator", SimpleNamespace(
                    current_for=lambda *_: current, open=open_browser,
                ))
                await _ensure_browser(SimpleNamespace(
                    db=db, session=session, run_id=uuid4(), execution_client=ExecutionClient(agent_id, frozenset()),
                    bound_options={"integration_id": str(integration_id)},
                ))
                return

            context = ToolContext(
                db=db, run_id=uuid4(), session=session, tool_call=ToolCall("shell", "shell_run", {}),
                root_files=RootFileService(session_id), integration_settings=IntegrationSettings(),
                ask_handler=authorize, execution_client=ExecutionClient(agent_id, frozenset({"shell.inspect", "shell.run"}), "/repo"),
            )
            assert not (await computer._shell_run(ShellRunArguments(command="pwd"), context)).is_error

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        tasks.create_task(do_work())
        await entered.wait()
        try:
            async with asyncio.timeout(1), sessions() as db:
                assert await db.scalar(select(ChatSession.id).where(ChatSession.id == session_id)) == session_id
        finally:
            finish.set()


async def test_unrelated_session_detail_does_not_wait_for_workspace_git_reply(one_connection, monkeypatch, agent_signing_dir):
    sessions, owner_id, workspace_id, agent_id = one_connection
    chat_id = uuid4()
    async with sessions.begin() as db:
        db.add(ChatSession(id=chat_id, user_id=owner_id, title="Unrelated chat"))
        await db.flush()
        db.add(Message(session_id=chat_id, role="user", content="Ready to read"))
        login_token, _ = await create_login_session(db, await db.get(UserAccount, owner_id))

    # Keep real authentication, route handling, the single-connection pool, and wire correlation.
    monkeypatch.setattr(db_session, "AsyncSessionFactory", sessions)
    monkeypatch.setattr(db_session, "view_engine", sessions.kw["bind"])
    manager = ExecutionAgentConnectionManager()
    monkeypatch.setattr(workspace_service, "execution_agent_connections", manager)
    sent = asyncio.Queue()
    agent_socket = AsyncMock(spec=WebSocket)
    agent_socket.send_text.side_effect = sent.put
    await manager.register(HelloMessage(
        type="hello", protocol_version=PROTOCOL_VERSION, nonce="ab" * 32, agent_id=agent_id, agent_version="test",
        computer_name="slow agent", platform="linux", operations=["git.changes"], home_directory="/repo",
    ), agent_socket, owner_id=owner_id)
    await sent.get()  # Signed welcome.

    app = FastAPI()
    app.include_router(workspace.router, prefix="/api")
    app.include_router(session_routes.router, prefix="/api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test",
        cookies={get_runtime_config().session_cookie_name: login_token},
    ) as client, asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        pending_git = tasks.create_task(client.get("/api/workspace/git-changes", params={
            "session_id": str(workspace_id), "execution_agent_id": str(agent_id), "current_directory": "/repo",
        }))
        wire = RequestMessage.model_validate_json((await sent.get()).split(":", 1)[1])
        assert (wire.operation, wire.arguments) == ("git.changes", {"path": "/repo"})
        async with asyncio.timeout(1):
            detail = (await client.get(f"/api/sessions/{chat_id}")).raise_for_status().json()
        assert (detail["id"], [message["content"] for message in detail["messages"]]) == (
            str(chat_id), ["Ready to read"],
        )
        assert not pending_git.done()
        await manager.receive(agent_id, agent_socket, ResponseMessage(
            type="response", id=wire.id, ok=True, result={"repository": "/repo", "files": [], "truncated": False},
        ).model_dump_json(by_alias=True))
        assert (await pending_git).raise_for_status().json()["repository"] == "/repo"


async def test_first_view_auth_and_delta_survive_agent_pool_exhaustion(one_connection, monkeypatch):
    sessions, owner_id, sid, _ = one_connection
    async with sessions.begin() as db:
        db.add(Message(session_id=sid, role="user", content="Ready"))
        login, _ = await create_login_session(db, await db.get(UserAccount, owner_id))
    monkeypatch.setattr(db_session, "AsyncSessionFactory", sessions)
    views = db_session.create_pool(interactive=True)
    monkeypatch.setattr(db_session, "view_engine", views)
    app = FastAPI()
    app.include_router(session_routes.router, prefix="/api")
    try:
        async with sessions.begin() as busy, httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test",
            cookies={get_runtime_config().session_cookie_name: login},
        ) as client, asyncio.timeout(3):
            await busy.connection()
            params = {"historyPreview": True, "firstView": True}
            first = (await client.get(f"/api/sessions/{sid}", params=params)).raise_for_status().json()
            params["historyCursor"] = first["historyCursor"]
            delta = (await client.get(f"/api/sessions/{sid}", params=params)).raise_for_status().json()
            assert (first["messages"][0]["content"], delta["historyBase"], delta["messages"]) == (
                "Ready", first["historyCursor"], [],
            )
    finally:
        await views.dispose()


async def test_session_first_view_does_not_wait_for_parallel_run_preflight(one_connection, monkeypatch):
    sessions, owner_id, run_session_id, agent_id = one_connection
    chat_id, second_session_id = uuid4(), uuid4()
    async with sessions.begin() as db:
        db.add_all([ChatSession(id=chat_id, user_id=owner_id, title="Foreground chat"),
                    ChatSession(id=second_session_id, user_id=owner_id, title="Second run")])
        login_token, _ = await create_login_session(db, await db.get(UserAccount, owner_id))

    entered, finish = asyncio.Queue(), asyncio.Event()
    profile = plan_profile()
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    monkeypatch.setattr(db_session, "AsyncSessionFactory", sessions)
    monkeypatch.setattr(db_session, "view_engine", sessions.kw["bind"])
    monkeypatch.setattr(runtime, "load_agent_profile", AsyncMock(return_value=profile))
    monkeypatch.setattr(runtime, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    monkeypatch.setattr(runtime.execution_agent_connections, "snapshot", lambda _: frozenset({
        "filesystem.resolve", "filesystem.read", "filesystem.glob", "filesystem.grep.extended",
    }))

    async def resolve(_agent_id, _operation, arguments, **_kwargs):
        entered.put_nowait(None)
        await finish.wait()
        return ResponseMessage(type="response", id=uuid4(), ok=True, result=arguments)

    monkeypatch.setattr(runtime.execution_agent_connections, "request", resolve)

    async def prepare(session_id):
        async with sessions() as db:
            await runtime.AgentRuntime._prepare_run(db, AgentRun(
                session_id=session_id, agent_profile_id=profile.id, model_config_id=model.id,
                execution_agent_id=agent_id, current_directory_snapshot="/repo",
            ))

    app = FastAPI()
    app.include_router(session_routes.router, prefix="/api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test",
        cookies={get_runtime_config().session_cookie_name: login_token},
    ) as client, asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(prepare(run_session_id))
        tasks.create_task(prepare(second_session_id))
        try:
            async with asyncio.timeout(1):
                await entered.get()
                await entered.get()
                detail = (await client.get(f"/api/sessions/{chat_id}", params={
                    "historyPreview": "true", "firstView": "true",
                })).raise_for_status().json()
            assert detail["id"] == str(chat_id)
        finally:
            finish.set()


@pytest.mark.parametrize("outcome", ["changed", "removed"])
async def test_queue_rechecks_selection_and_removal_before_start(one_connection, monkeypatch, outcome):
    from mato_loop_backend.models import QueuedMessage
    from mato_loop_backend.sessions import message_queue

    sessions, _, session_id, agent_id = one_connection
    request_id = uuid4()
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", sessions)
    async with sessions.begin() as db:
        session = await db.get(ChatSession, session_id)
        session.preferred_execution_agent_id = agent_id
        session.current_directory = "/worktree/subdir"
        entry = await message_queue.enqueue(db, session, request_id, {"content": "Continue"})
        if outcome == "changed":
            session.current_directory = "/other"
        else:
            await db.delete(entry)
    await message_queue.deliver_next(session_id)
    async with sessions() as db:
        run, entry = await db.get(AgentRun, request_id), await db.get(QueuedMessage, request_id)
        assert run is None
        if outcome == "removed":
            assert entry is None
        else:
            assert entry.paused and entry.error_code == "session.queueContextChanged"


@pytest.mark.parametrize("mode,available", [("local", True), ("worktree", True), ("worktree", False)])
async def test_missing_project_directory_keeps_submission_and_reports_in_chat(one_connection, monkeypatch, mode, available):
    from mato_loop_backend.models import Project, QueuedMessage
    from mato_loop_backend.sessions import message_queue, service

    sessions, owner_id, session_id, agent_id = one_connection
    first, second = uuid4(), uuid4()
    async with sessions.begin() as db:
        project = Project(id=uuid4(), user_id=owner_id, name="Project", default_execution_agent_id=agent_id,
                          default_current_directory="/project")
        db.add(project)
        await db.flush()
        agent = await db.get(ExecutionAgent, agent_id)
        agent.external_filesystem_policy = "ask"
        session = await db.get(ChatSession, session_id)
        session.project_id = project.id
        session.title_generation_status = "completed"
        session.preferred_execution_agent_id = agent_id
        session.current_directory = "/missing"
        session.workspace_mode = mode
        if mode == "worktree":
            session.coding_workspace = {"mode": mode, "path": "/missing", "repository": "/original",
                                        "commonDirectory": "/original/.git", "executionAgentId": str(agent_id)}

    async def resolve(_agent_id, operation, arguments, **_kwargs):
        assert operation == "filesystem.resolve"
        async with asyncio.timeout(2), sessions() as db:
            assert await db.scalar(select(Message.id).where(Message.session_id == session_id, Message.role == "user"))
        if arguments["path"] == "/project" and available:
            return ResponseMessage(type="response", id=uuid4(), ok=True, result=arguments)
        return ResponseMessage(type="response", id=uuid4(), ok=False, error={"code": "path.notFound"})

    manager = runtime.execution_agent_connections
    monkeypatch.setattr(manager, "request", resolve)
    monkeypatch.setattr(manager, "snapshot", lambda _: frozenset({"filesystem.resolve"}))
    monkeypatch.setattr(manager, "generation", lambda _: 1)
    monkeypatch.setattr(message_queue, "AsyncSessionFactory", sessions)
    monkeypatch.setattr(runtime, "AsyncSessionFactory", sessions)
    monkeypatch.setattr(message_queue, "schedule_delivery", lambda _: None)
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    ai = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    monkeypatch.setattr(runtime, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(service, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(runtime.AgentRuntime, "_schedule_run", lambda _: None)
    monkeypatch.setattr(runtime.AgentRuntime, "_execute_loop", execute := AsyncMock())
    monkeypatch.setattr(runtime.AgentRuntime, "_finalize_run_files", AsyncMock())
    monkeypatch.setattr(runtime.NotificationService, "deliver_message_after_commit", AsyncMock())
    monkeypatch.setattr(runtime.run_events, "publish", publish := AsyncMock())

    for request_id in (first, second):
        async with sessions() as db:
            user = await db.get(UserAccount, owner_id)
            await service.send_message(session_id, session_routes.SendMessageRequest(
                content="Continue", enqueue=True, run_id=request_id,
            ), user, db, attachments=None, ios_origin=request_id == first, owned_session_query=service.get_owned_session,
                duplicate_submission=AsyncMock(return_value=None), message_serializer=lambda _: {})
    await message_queue.deliver_next(session_id)
    await runtime.AgentRuntime._run(first)

    async with sessions() as db:
        run = await db.get(AgentRun, first)
        user_message = await db.get(Message, run.input_message_id)
        waiting = await db.get(QueuedMessage, second)
        assert user_message.provider_data["_matoloop"]["iosOrigin"] and "_iosOrigin" not in waiting.payload
        host = next(call.args[1] for call in publish.await_args_list if call.args[1]["type"] == "message.completed")
        context = await runtime.AgentRuntime._records(db, session_id, for_context=True)
        assert (context, host["message"]["origin"], host["message"]["state"], execute.await_count,
                waiting.payload["_workspace"][1]) == (
            [user_message], "host", "normal" if available else "error", int(available),
            "/project" if available else "/missing",
        )

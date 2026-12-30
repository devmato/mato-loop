import json
import logging
import sys
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import delete, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.applications import Starlette
from starlette.routing import Mount

import mato_loop_backend.diagnostics.mcp as diagnostics_mcp
from mato_loop_backend.api.routes import diagnostics, sessions
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.diagnostics import logs
from mato_loop_backend.diagnostics.service import record_diagnostic_event, stop_diagnostic_writer
from mato_loop_backend.models import (
    ApprovalRequest,
    ChatSession,
    DiagnosticEvent,
    Message,
    UserAccount,
)
from mato_loop_backend.security import hash_token, require_user
from mato_loop_backend.settings.models import TrustLevel
from mato_loop_backend.voice.controller import Sessions
from mato_loop_backend.voice.service import LiveConnection, VoiceCoordinator


async def test_debug_token_verifier_binds_active_admin(monkeypatch) -> None:
    user = UserAccount(
        id=uuid4(),
        username="admin",
        is_active=True,
        is_admin=True,
        debug_token_hash=hash_token("secret"),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = user

    @asynccontextmanager
    async def session_factory():
        yield db

    monkeypatch.setattr(diagnostics_mcp, "AsyncSessionFactory", session_factory)

    access = await diagnostics_mcp.DebugTokenVerifier().verify_token("secret")

    assert access is not None
    assert access.subject == str(user.id)
    assert access.scopes == ["debug:read"]
    statement = db.scalar.await_args.args[0].compile(dialect=postgresql.dialect())
    sql = str(statement)
    assert "user_accounts.debug_token_hash" in sql
    assert "user_accounts.is_active IS true" in sql
    assert "user_accounts.group_id =" in sql and "admin" in statement.params.values()
    assert hash_token("secret") in statement.params.values()


async def test_debug_token_verifier_rejects_unknown_token(monkeypatch) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None

    @asynccontextmanager
    async def session_factory():
        yield db

    monkeypatch.setattr(diagnostics_mcp, "AsyncSessionFactory", session_factory)

    assert await diagnostics_mcp.DebugTokenVerifier().verify_token("unknown") is None


async def test_debug_tool_errors_do_not_expose_exception_text() -> None:
    async def broken() -> dict:
        raise RuntimeError("database password leaked")

    result = await diagnostics_mcp._safe_tool(broken)()

    assert result == {
        "error": {"code": "debug.queryFailed", "message": "The debug query failed."}
    }


def test_debug_list_content_is_bounded() -> None:
    payload = diagnostics_mcp._compact_message(
        {"content": "x" * 3_000, "toolCalls": [{"arguments": "y" * 3_000}]}
    )

    assert len(payload["content"]) == 2_000
    assert payload["contentLength"] == 3_000
    assert payload["toolCalls"] is None
    assert payload["detailFields"]["toolCalls"] > 3_000


def test_debug_approval_payload_includes_resolution_without_duplicate_details() -> None:
    resolved_at = datetime.now(UTC)
    approval = ApprovalRequest(
        id=uuid4(),
        user_id=uuid4(),
        action_kind="shell_run",
        risk_level="low",
        title="Run command?",
        summary="Command may have side effects.",
        capability="shell.read",
        resource_type="shell_command",
        resource_scope="{}",
        payload={"tool": "shell_run"},
        available_decisions=["allow_once", "deny"],
        status="approved",
        decision="allow_once",
        created_at=resolved_at - timedelta(seconds=1),
        resolved_at=resolved_at,
    )

    payload = diagnostics_mcp._debug_approval_payload(approval)

    assert payload["decision"] == "allow_once"
    assert payload["resolvedAt"] == resolved_at.isoformat()
    assert payload["payload"] == {"tool": "shell_run"}
    assert "details" not in payload


async def test_unavailable_debug_mount_returns_controlled_error() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=diagnostics_mcp.DebugMcpMount()),
        base_url="https://matoloop.test",
    ) as client:
        response = await client.get("/mcp")

    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "debug.unavailable",
            "message": "The debug service is unavailable.",
        }
    }


async def test_debug_mcp_http_authenticates_and_filters_sessions(monkeypatch, tmp_path) -> None:
    user = UserAccount(id=uuid4(), username="admin", is_active=True, is_admin=True)
    session = ChatSession(
        id=uuid4(),
        user_id=user.id,
        title="Broken chat",
        session_type="chat",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = user
    scalar_result = MagicMock()
    scalar_result.all.return_value = [session]
    db.scalars.return_value = scalar_result

    @asynccontextmanager
    async def session_factory():
        yield db

    monkeypatch.setattr(diagnostics_mcp, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(logs, "get_runtime_config", lambda: SimpleNamespace(data_dir=tmp_path))
    (tmp_path / "logs").mkdir()
    log_record = {
        "timestamp": "2026-10-06T14:58:13+00:00",
        "level": "WARNING",
        "logger": "mato_loop_backend.integrations.mcp.oauth",
        "message": "Login failed",
    }
    (tmp_path / "logs" / "backend.log").write_text(json.dumps(log_record) + "\n")
    server, mcp_app = diagnostics_mcp.create_debug_mcp()
    app = Starlette(routes=[Mount("/api/debug", app=mcp_app)])
    transport = httpx.ASGITransport(app=app)

    async with server.session_manager.run():
        async with httpx.AsyncClient(
            transport=transport,
            base_url="https://matoloop.test",
            headers={"Authorization": "Bearer secret"},
        ) as client:
            async with streamable_http_client(
                "https://matoloop.test/api/debug/mcp", http_client=client
            ) as (read, write, _session_id):
                async with ClientSession(read, write) as mcp_session:
                    await mcp_session.initialize()
                    result = await mcp_session.call_tool("list_sessions", {"limit": 1})
                    log_result = await mcp_session.call_tool(
                        "get_backend_logs", {"limit": 1, "level": "WARNING"}
                    )

    assert result.isError is False
    assert result.structuredContent == {
        "items": [
            {
                "id": str(session.id),
                "title": "Broken chat",
                "type": "chat",
                "projectId": None,
                "parentSessionId": None,
                "currentDirectory": None,
                "createdAt": session.created_at.isoformat(),
                "updatedAt": session.updated_at.isoformat(),
            }
        ]
    }
    statement = db.scalars.await_args.args[0].compile(dialect=postgresql.dialect())
    assert user.id in statement.params.values()
    assert log_result.structuredContent == {"items": [log_record], "truncated": False}


def test_backend_logs_rotate_filter_and_bound(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        logs, "get_runtime_config", lambda: SimpleNamespace(data_dir=tmp_path, log_level="INFO")
    )
    logger = logging.getLogger("mato_loop_backend")
    previous_level = logger.level
    handler = logs.install_backend_log_handler()
    try:
        logger.info("Skip below minimum severity")
        logger.warning("Before rotation")
        handler.doRollover()
        child = logging.getLogger("mato_loop_backend.integrations.mcp.oauth")
        child.warning("After rotation")
        assert [record["message"] for record in logs.read_backend_logs(2, level="WARNING")["items"]] == [
            "Before rotation", "After rotation",
        ]
        assert [record["message"] for record in logs.read_backend_logs(2, child.name)["items"]] == [
            "After rotation",
        ]
        for _ in range(140):
            child.warning("x" * 8_000)
        result = logs.read_backend_logs(500)
        assert result["truncated"] and len(json.dumps(result)) <= logs.MAX_REPLY_CHARACTERS
        assert all(file.stat().st_size <= logs.MAX_LOG_BYTES for file in (tmp_path / "logs").iterdir())
    finally:
        logger.removeHandler(handler)
        handler.close()
        logger.setLevel(previous_level)


def test_backend_log_tracebacks_exclude_exception_values() -> None:
    try:
        raise RuntimeError("private-token")
    except RuntimeError:
        record = logging.LogRecord("mato_loop_backend", logging.ERROR, "", 0, "Operation failed", (), sys.exc_info())
    text = logs.BackendLogFormatter().format(record)
    assert "private-token" not in text and json.loads(text)["exceptionType"] == "RuntimeError"


async def test_debug_mcp_loads_owner_model_defaults(monkeypatch) -> None:
    user = UserAccount(id=uuid4(), username="admin", is_active=True, is_admin=True)
    session = ChatSession(id=uuid4(), user_id=user.id, agent_profile_id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = user

    @asynccontextmanager
    async def session_factory():
        yield db

    profile_ai = AsyncMock(side_effect=RuntimeError("stop after profile lookup"))
    monkeypatch.setattr(diagnostics_mcp, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(diagnostics_mcp, "_owned_session", AsyncMock(return_value=session))
    monkeypatch.setattr(diagnostics_mcp, "load_effective_ai", profile_ai)
    server, mcp_app = diagnostics_mcp.create_debug_mcp()
    app = Starlette(routes=[Mount("/api/debug", app=mcp_app)])

    async with server.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://matoloop.test",
            headers={"Authorization": "Bearer secret"},
        ) as client:
            async with streamable_http_client(
                "https://matoloop.test/api/debug/mcp", http_client=client
            ) as (read, write, _session_id):
                async with ClientSession(read, write) as mcp_session:
                    await mcp_session.initialize()
                    await mcp_session.call_tool("inspect_session", {"session_id": str(session.id)})
                    await mcp_session.call_tool(
                        "inspect_tool_access", {"session_id": str(session.id)}
                    )

    assert profile_ai.await_args_list[0].args[1:] == (user.id,)
    assert profile_ai.await_args_list[1].args[1:] == (user.id,)


@pytest.mark.parametrize(("enabled", "same_owner", "extra", "status"), [
    (False, True, {}, 403),
    (True, False, {}, 403),
    (True, True, {"content": "fixture"}, 422),
    (True, True, {"kind": "sessionLoad", "phase": "request"}, 422),
    (True, True, {"kind": "sessionLoad", "outcome": "timeout"}, 422),
    (True, True, {"kind": "sessionLoad", "phase": "unknown", "outcome": "failed"}, 422),
    (True, True, {"kind": "sessionLoad", "phase": "history", "outcome": "unknown"}, 422),
    (True, True, {"kind": "sessionOpen", "phase": "request", "outcome": "timeout"}, 422),
])
async def test_frontend_diagnostics_rejects_disabled_wrong_owner_or_unlisted_data(enabled, same_owner, extra, status) -> None:
    user = UserAccount(id=uuid4(), is_admin=True, debug_token_hash="set" if enabled else None)
    app = FastAPI()
    app.include_router(diagnostics.router, prefix="/api")
    app.dependency_overrides[require_user] = lambda: user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/diagnostics/frontend", json={
            "ownerId": str(user.id if same_owner else uuid4()),
            "events": [{"kind": "longTask", "durationMs": 77, **extra}],
        })
    assert response.status_code == status


async def test_debug_mcp_postgres_isolates_two_admins(request) -> None:
    if not request.config.getoption("--debug-db"):
        pytest.skip("requires --debug-db")
    first = UserAccount(
        username=f"debug-{uuid4()}",
        is_active=True,
        is_admin=True,
        debug_token_hash=hash_token("first-secret"),
    )
    second = UserAccount(
        username=f"debug-{uuid4()}",
        is_active=True,
        is_admin=True,
    )
    async with AsyncSessionFactory() as db:
        db.add_all([first, second])
        await db.flush()
        own = ChatSession(user_id=first.id, title="Own diagnostic session")
        foreign = ChatSession(user_id=second.id, title="Foreign diagnostic session")
        db.add_all([own, foreign])
        await db.flush()
        created_at = datetime.now(UTC)
        messages = [
            Message(
                session_id=own.id,
                role=role,
                content=f"message-{index}",
                created_at=created_at + timedelta(seconds=index),
            )
            for index, role in enumerate(("user", "assistant", "tool", "assistant"))
        ]
        db.add_all(messages)
        # The unread session must survive the Home cutoff, unlike the seventh newer, read session.
        db.add_all(ChatSession(user_id=first.id, title=f"Recent {i}", created_at=created_at + timedelta(minutes=i))
                   for i in range(1, 8))
        await db.commit()

    speech = 'Um ein Uhr fünf.'
    address = f'demo-{first.id.hex[:8]}@example.org'
    async with AsyncSessionFactory() as db:
        for owner, chat in ((first, own), (second, foreign)):
            live = LiveConnection(
                id=uuid4(), session_id=chat.id, user_id=owner.id, model_id=uuid4(), endpoint=None,
                api_key='', binding='', pseudonymize=False, trust=TrustLevel.PRIVATE, phase='listening',
                socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
            )
            assert await VoiceCoordinator()._speak(live, speech, db=db)
            assert bool(live.playback.trace_id) == (owner is first)
            live.client_playing(live.playback.trace_id or 'unrequested')
            lookup = Sessions(view='projects', project='Sonobin')
            await live.trace_decision(db, f'Kennst du Sonobin von {address}?', lookup, 'transcript')
            await live.trace_lookup_result('projects', matches=[{'name': 'Sonobin', 'chats': 0}])
            await live.trace_decision(db, 'Wie lautet mein Passwort?', lookup, 'transcript')
            assert not live.turn.trace_lookup
    await stop_diagnostic_writer()
    await record_diagnostic_event(
        first.id, "test.cross-owner", component="test", session_id=foreign.id
    )
    async with AsyncSessionFactory() as db:
        events = await db.execute(select(DiagnosticEvent.user_id, DiagnosticEvent.event_type).where(
            DiagnosticEvent.user_id.in_([first.id, second.id]),
        ))
    assert set(events) == {(first.id, kind) for kind in (
        'voice.speech_requested', 'voice.tts_input', 'voice.playback_started', 'voice.decision', 'voice.lookup',
    )}
    for tool, code in (("read", "file.notFound"), ("read", None), ("webfetch", "web.fetchFailed")):
        await record_diagnostic_event(
            first.id, "tool.completed", component="tool", session_id=own.id,
            payload={"name": tool, "errorCode": code},
        )
    large_payload = {"messages": [{"content": "ä" * 1_350_000}], "tools": []}
    await record_diagnostic_event(
        first.id, "model.started", component="provider", session_id=own.id, payload=large_payload,
    )

    server, mcp_app = diagnostics_mcp.create_debug_mcp()
    app = FastAPI()
    app.include_router(sessions.router, prefix="/api")
    app.include_router(diagnostics.router, prefix="/api")
    app.dependency_overrides[require_user] = lambda: first
    app.mount("/api/debug", mcp_app)
    transport = httpx.ASGITransport(app=app)
    try:
        async with server.session_manager.run():
            async with httpx.AsyncClient(
                transport=transport,
                base_url="https://matoloop.test",
                headers={"Authorization": "Bearer first-secret"},
            ) as client:
                started = datetime.now(UTC)
                action_id = str(uuid4())
                first_view = {"historyPreview": "true", "firstView": "true"}
                response = await client.get(
                    f"/api/sessions/{own.id}", params=first_view, headers={"X-Session-Open-Id": action_id},
                )
                response.raise_for_status()
                await stop_diagnostic_writer()
                request_id = response.headers["X-Request-ID"]
                assert request_id != action_id
                invalid = await client.get(
                    f"/api/sessions/{own.id}", params=first_view, headers={"X-Session-Open-Id": "not-a-uuid"},
                )
                invalid.raise_for_status()
                home = await client.post(
                    "/api/sessions/home?view=status", json={"retainedIds": [str(foreign.id)]},
                    headers={"X-Session-Open-Id": action_id},
                )
                home.raise_for_status()
                *recent, row = home.json()["items"]
                assert [item["title"] for item in recent] == [f"Recent {i}" for i in range(7, 1, -1)]
                assert row["id"] == str(own.id) and row["hasUnreadMessages"] and "activityAt" in row
                assert {"preferredExecutionAgentId", "currentDirectory"} <= row.keys()
                assert "workspaceMode" not in row
                assert "sessionProfile" not in row
                home_id = home.headers["X-Request-ID"]
                sample = {"kind": "sessionOpen", "durationMs": 77, "correlationId": request_id, "variant": "cold"}
                load = {"kind": "sessionLoad", "durationMs": 5000, "actionId": action_id, "phase": "request"}
                assert (await client.post("/api/diagnostics/frontend", json={
                    "ownerId": str(first.id),
                    "events": [
                        {**sample, "sessionId": str(own.id)},
                        {**sample, "sessionId": str(foreign.id), "durationMs": 90},
                        {**load, "sessionId": str(foreign.id), "outcome": "failed"},
                        *({**load, "sessionId": str(own.id), "outcome": outcome}
                          for outcome in ("slow", "timeout", "failed", "cancelled", "recovered")),
                        {"kind": "homeOpen", "durationMs": 82, "correlationId": home_id, "variant": "mountCold"},
                        {"kind": "request", "durationMs": 75, "correlationId": home_id, "variant": "home"},
                    ],
                })).status_code == 204
                await stop_diagnostic_writer()
                async with streamable_http_client(
                    "https://matoloop.test/api/debug/mcp", http_client=client
                ) as (read, write, _session_id):
                    async with ClientSession(read, write) as mcp_session:
                        await mcp_session.initialize()
                        home_trace = await mcp_session.call_tool("get_diagnostics", {"correlation_id": home_id})
                        segments = await mcp_session.call_tool('get_diagnostics', {
                            'session_id': str(own.id), 'event_type': 'voice.tts_input',
                        })
                        segment, = segments.structuredContent['items']
                        assert 'text' not in segment['payload'] and 'text' in segment['detailFields']
                        playback = await mcp_session.call_tool('get_diagnostics', {
                            'correlation_id': segment['correlationId'], 'event_type': 'voice.playback_started',
                        })
                        started_event, = playback.structuredContent['items']
                        assert all(started_event['payload'][k] == segment['payload'][k] for k in ('turnId', 'playbackId'))
                        detail = await mcp_session.call_tool('get_diagnostic_event', {'event_id': segment['id']})
                        assert json.loads(detail.structuredContent['content'])['text'] == speech
                        for kind in ('voice.decision', 'voice.lookup'):
                            listing = await mcp_session.call_tool('get_diagnostics', {
                                'event_type': kind, 'correlation_id': segment['correlationId'],
                                **({'tool_name': 'sessions'} if kind == 'voice.decision' else {}),
                            })
                            event, = listing.structuredContent['items']
                            assert 'Sonobin' not in str(event) and event['payload']['turnId'] == segment['payload']['turnId']
                            detail = await mcp_session.call_tool('get_diagnostic_event', {'event_id': event['id']})
                            data = json.loads(detail.structuredContent['content'])
                            if kind == 'voice.decision':
                                assert data['name'] == 'sessions' and data['details']['transcript'].startswith('Kennst du Sonobin')
                                assert address not in str(data)
                                assert data['details']['arguments'] == lookup.model_dump()
                            else:
                                assert data['details']['matches'] == [{'name': 'Sonobin', 'chats': 0}]
                        trace = {event["type"]: event["payload"] for event in home_trace.structuredContent["items"]}
                        assert trace["frontend.homeOpen"]["durationMs"] == 82 and trace["frontend.request"]["durationMs"] == 75
                        assert trace["http.request"]["route"] == "/sessions/home"
                        assert trace["http.request"]["homeSessionCount"] == 7
                        assert "actionId" not in trace["http.request"]
                        unlinked = await mcp_session.call_tool("get_diagnostics", {
                            "correlation_id": invalid.headers["X-Request-ID"],
                        })
                        assert "actionId" not in unlinked.structuredContent["items"][0]["payload"]
                        linked = await mcp_session.call_tool("get_diagnostics", {"action_id": action_id})
                        events = linked.structuredContent["items"]
                        assert {event["payload"]["actionId"] for event in events} == {action_id}
                        assert sorted(event["type"] for event in events) == ["frontend.sessionLoad"] * 5 + ["http.request"]
                        errors = await mcp_session.call_tool("get_diagnostics", {"action_id": action_id, "errors_only": True})
                        assert sorted(
                            (event["payload"]["phase"], event["payload"]["outcome"])
                            for event in errors.structuredContent["items"]
                        ) == [("request", "failed"), ("request", "timeout")]
                        result = await mcp_session.call_tool("list_sessions", {"limit": 100})
                        timing = await mcp_session.call_tool("get_diagnostics", {
                            "event_type": "http.request", "session_id": str(own.id),
                            "route": "/sessions/{session_id}", "correlation_id": request_id,
                            "since": started.isoformat(), "until": datetime.now(UTC).isoformat(),
                        })
                        frontend = await mcp_session.call_tool("get_performance_summary", {
                            "component": "frontend", "action": "sessionOpen",
                        })
                        assert [(row["count"], row["median"]) for row in frontend.structuredContent["items"]] == [(1, 77)]
                        samples = await mcp_session.call_tool("get_performance_summary", {
                            "component": "frontend", "session_id": str(own.id),
                        })
                        assert samples.structuredContent["items"] == frontend.structuredContent["items"]
                        expired = await mcp_session.call_tool("get_performance_summary", {
                            "until": (started - timedelta(days=15)).isoformat(),
                        })
                        assert expired.structuredContent["error"]["code"] == "validation.invalid"
                        filtered = await mcp_session.call_tool("get_diagnostics", {
                            "session_id": str(own.id), "tool_name": "read", "errors_only": True, "limit": 1,
                        })
                        large_list = await mcp_session.call_tool("get_diagnostics", {
                            "session_id": str(own.id), "event_type": "model.started", "limit": 1,
                        })
                        summary, = large_list.structuredContent["items"]
                        assert summary["payload"] == {} and summary["payloadOmitted"] is True
                        assert summary["payloadBytes"] > 2_700_000
                        pages = []
                        offset = 0
                        while offset is not None:
                            chunk = await mcp_session.call_tool("get_diagnostic_event", {
                                "event_id": summary["id"], "offset": offset, "limit": 50_000,
                            })
                            page = chunk.structuredContent
                            assert len(page["content"]) <= 50_000 and page["event"] == summary
                            pages.append(page["content"])
                            offset = page["nextOffset"]
                        assert json.loads("".join(pages)) == large_payload
                        first_page = await mcp_session.call_tool(
                            "get_messages", {"session_id": str(own.id), "page_size": 2}
                        )
                        second_page = await mcp_session.call_tool(
                            "get_messages",
                            {
                                "session_id": str(own.id),
                                "page_size": 2,
                                "cursor": first_page.structuredContent["nextCursor"],
                            },
                        )
        titles = {item["title"] for item in result.structuredContent["items"]}
        assert "Own diagnostic session" in titles
        assert "Foreign diagnostic session" not in titles
        assert [
            (event["correlationId"], event["payload"]["variant"], event["payload"]["responseBytes"])
            for event in timing.structuredContent["items"]
        ] == [(request_id, "firstView", len(response.content))]
        assert [event["payload"] for event in filtered.structuredContent["items"]] == [
            {"name": "read", "errorCode": "file.notFound"},
        ]
        assert [item["id"] for item in first_page.structuredContent["items"]] == [
            str(messages[2].id),
            str(messages[3].id),
        ]
        assert first_page.structuredContent["nextCursor"] == str(messages[2].id)
        assert [item["id"] for item in second_page.structuredContent["items"]] == [
            str(messages[0].id),
            str(messages[1].id),
        ]
        assert second_page.structuredContent["nextCursor"] is None
    finally:
        async with AsyncSessionFactory() as db:
            await db.execute(delete(UserAccount).where(UserAccount.id.in_([first.id, second.id])))
            await db.commit()
        await engine.dispose()

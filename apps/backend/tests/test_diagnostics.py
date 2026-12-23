import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from runtime_helpers import _runtime_setup
from sqlalchemy import delete, select

import mato_loop_backend.diagnostics.service as diagnostics_service
import mato_loop_backend.providers.service as provider_service
from mato_loop_backend.agent import model_turn
from mato_loop_backend.agent.noninteractive import NoninteractiveRun
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.diagnostics.performance import summarize_performance
from mato_loop_backend.models import ChatSession, DiagnosticEvent, UserAccount
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.openai_compatible import _ensure_success
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings import GeneralSettings, SettingsStore


def test_performance_summary_reports_distribution_only_for_comparison_samples() -> None:
    rows = [("http.request", "new", None, "firstView", True, value, "/sessions/{session_id}") for value in range(1, 21)]
    rows.append(("http.request", "new", None, "firstView", False, 2_000, "/sessions/{session_id}"))
    for event_type in ("frontend.interaction", "frontend.longTask", "frontend.sessionOpen"):
        rows.extend((event_type, "new", None, None, None, value, None) for value in range(51, 71))
    result = summarize_performance(rows, "durationMs")
    assert {(row["eventType"], row["cohort"]): (row["count"], row["mean"], row["median"], row["p95"], row["max"])
            for row in result["items"]} == {
        ("http.request", "comparison"): (20, 10.5, 10.5, 19, 20),
        ("http.request", "operational"): (1, None, None, None, 2_000),
        ("frontend.interaction", "clientSlow"): (20, None, None, None, 70),
        ("frontend.longTask", "clientSlow"): (20, None, None, None, 70),
        ("frontend.sessionOpen", "client"): (20, 60.5, 60.5, 69, 70),
    }


@pytest.mark.usefixtures("skill_library")
@pytest.mark.parametrize(("debug", "status", "error_type", "fields", "session_type"), [
    (True, 400, "invalid_request_error", {"errorCode": "provider.requestFailed", "providerErrorType": "invalid_request_error"}, "chat"),
    (True, 401, "authentication_error", {"errorCode": "provider.authenticationFailed", "providerErrorType": "authentication_error"}, "chat"),
    (True, 429, "SECRET-fixture", {"errorCode": "provider.rateLimited", "providerErrorType": "unrecognized"}, "chat"),
    (False, 400, "invalid_request_error", None, "chat"),
    (True, 400, "invalid_request_error", None, "ephemeral"),
])
async def test_model_failure_records_only_safe_details_when_debugging(monkeypatch, debug, status, error_type, fields, session_type):
    db, run, *_ = await _runtime_setup(monkeypatch, [])
    (await db.get(ChatSession, run.session_id)).session_type = session_type
    if session_type == "ephemeral":
        run._noninteractive = NoninteractiveRun(
            workflow="Summarize the message.",
            allowed_actions={},
            on_phase=lambda _: None,
            timeout=5,
            usage_surface="outlook",
            max_tool_calls=0,
            max_output_tokens=1400,
        )
    record = Mock()
    monkeypatch.setattr(model_turn, "diagnostic_access_active", AsyncMock(return_value=debug))
    monkeypatch.setattr(model_turn, "schedule_diagnostic_event", record)

    async def fail(*_args, **_kwargs):
        response = httpx.Response(status, json={"error": {"type": error_type, "message": "private provider message"}})
        await _ensure_success(response, redact_errors=True)

    monkeypatch.setattr(ProviderService, "complete_chat", staticmethod(fail))
    with pytest.raises(ProviderError):
        await AgentRuntime._execute_loop(db, run)

    assert [call.kwargs["payload"] for call in record.call_args_list if call.args[1] == "model.failed"] == (
        [{"exceptionClass": "ProviderError", "statusCode": status, **fields}] if fields is not None else []
    )


@pytest.mark.usefixtures("skill_library")
@pytest.mark.parametrize("debug", [True, False])
async def test_chat_transport_records_safe_abort_for_openai_compatible(monkeypatch, debug):
    complete = ProviderService.complete_chat
    db, run, *_ = await _runtime_setup(monkeypatch, [])
    record = Mock()
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _request: httpx.Response(400, json={
        "error": {"type": "invalid_request_error", "code": "UpstreamBusy", "param": "model",
                  "message": "private provider message"},
    }))
    monkeypatch.setattr(ProviderService, "complete_chat", staticmethod(complete))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    monkeypatch.setattr(provider_service, "start_attempt", AsyncMock(return_value=None))
    monkeypatch.setattr(model_turn, "diagnostic_access_active", AsyncMock(return_value=debug))
    monkeypatch.setattr(model_turn, "schedule_diagnostic_event", record)

    with pytest.raises(ProviderError):
        await AgentRuntime._execute_loop(db, run)

    assert [
        {key: value for key, value in call.kwargs["payload"].items() if key != "elapsedMs"}
        for call in record.call_args_list if call.args[1] == "model.transportFailed"
    ] == ([{
        "attempt": 1, "transport": "http", "stage": "receive", "reused": False,
        "inputMode": "full", "receivedEvent": False, "statusCode": 400,
        "errorCode": "provider.requestFailed", "exceptionClass": "ProviderError",
        "providerErrorType": "invalid_request_error", "providerErrorCode": "UpstreamBusy",
        "providerErrorParam": "model", "responseStarted": False,
        "retryDecision": "abort", "retryReason": "nonRetryableError",
    }] if debug else [])


async def test_global_budget_rotates_across_admins_without_evicting_for_oversized_events(request):
    if not request.config.getoption("--debug-db"):
        pytest.skip("requires --debug-db")
    admins = [UserAccount(username=f"debug-{uuid4()}", is_active=True, is_admin=True,
                          debug_token_hash=uuid4().hex) for _ in range(2)]
    async with AsyncSessionFactory() as db:
        previous = await SettingsStore.load_optional(db, GeneralSettings, for_update=True)
        settings = (previous or GeneralSettings()).model_copy(update={"debug_storage_budget_mb": 3})
        await SettingsStore.save(db, settings)
        db.add_all(admins)
        await db.commit()
    ids = [admin.id for admin in admins]

    async def events():
        async with AsyncSessionFactory() as db:
            return (await db.scalars(select(DiagnosticEvent).where(
                DiagnosticEvent.user_id.in_(ids)
            ).order_by(DiagnosticEvent.created_at))).all()

    async def record(owner, name, size, seconds):
        await diagnostics_service.record_diagnostic_event(
            owner, name, component="test", payload={"context": "x" * size},
            occurred_at=now + timedelta(seconds=seconds),
        )

    now = datetime.now(UTC)
    try:
        await record(ids[0], "old", 500_000, 0)
        await asyncio.gather(record(ids[1], "middle", 1_200_000, 1), record(ids[0], "new", 1_500_000, 2))
        await record(ids[1], "oversized", 3_000_000, 3)
        remaining = await events()
        assert [event.event_type for event in remaining] == ["middle", "new", "oversized"]
        assert sum(event.payload_bytes for event in remaining) <= settings.debug_storage_budget_bytes
        assert len(remaining[1].payload["context"]) == 1_500_000
        assert remaining[2].payload == {
            "truncated": True, "originalBytes": 3_000_015, "availableKeys": ["context"],
        }
    finally:
        async with AsyncSessionFactory() as db:
            if previous is None:
                await SettingsStore.delete(db, GeneralSettings)
            else:
                await SettingsStore.save(db, previous)
            await db.execute(delete(UserAccount).where(UserAccount.id.in_(ids)))
            await db.commit()
        await engine.dispose()


@pytest.fixture
def isolated_diagnostic_writer(monkeypatch):
    monkeypatch.setattr(diagnostics_service, "_pending_events", deque())
    monkeypatch.setattr(diagnostics_service, "_writer_task", None)


@pytest.mark.usefixtures("isolated_diagnostic_writer")
async def test_diagnostic_schedule_runs_in_background(monkeypatch) -> None:
    record = AsyncMock()
    monkeypatch.setattr(diagnostics_service, "record_diagnostic_event", record)

    try:
        diagnostics_service.schedule_diagnostic_event("user", "test", component="test")
        record.assert_not_awaited()
    finally:
        await diagnostics_service.stop_diagnostic_writer()

    record.assert_awaited_once()
    assert record.await_args.args == ("user", "test")
    assert record.await_args.kwargs["component"] == "test"
    assert record.await_args.kwargs["occurred_at"].tzinfo is not None


@pytest.mark.usefixtures("isolated_diagnostic_writer")
async def test_diagnostic_backlog_waits_before_starting_another_write(monkeypatch) -> None:
    writing, release = asyncio.Event(), asyncio.Event()

    async def hold_write(*args, **kwargs):
        writing.set()
        await release.wait()

    record = AsyncMock(side_effect=hold_write)
    monkeypatch.setattr(diagnostics_service, "record_diagnostic_event", record)
    try:
        for index in range(10):
            diagnostics_service.schedule_diagnostic_event(uuid4(), f"tool.{index}", component="tool")
        async with asyncio.timeout(1):
            await writing.wait()
        record.assert_awaited_once()
    finally:
        release.set()
        await diagnostics_service.stop_diagnostic_writer()

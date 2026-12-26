import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from mato_loop_backend.api.errors import register_error_handlers
from mato_loop_backend.api.routes import automations as routes
from mato_loop_backend.api.routes.automations import AutomationRequest, ScheduleRequest
from mato_loop_backend.api.routes.notifications import _notification_payload
from mato_loop_backend.automations import (
    AutomationError,
    AutomationService,
    advance_schedule,
    automation_impact_token,
    next_run_at,
    runtime_snapshot,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import (
    AgentRun,
    Automation,
    AutomationRun,
    AutomationSchedule,
    ChatSession,
    Message,
    Notification,
    UserAccount,
)
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.security import require_user
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.arguments import ListAutomationsArguments
from mato_loop_backend.tools.automations import _list_automations


def test_cron_uses_debian_dst_semantics_and_rejects_six_fields() -> None:
    spring = next_run_at(
        "30 2 * * *", "Europe/Berlin", datetime(2026, 3, 28, 12, tzinfo=UTC)
    )
    first_fall = next_run_at(
        "30 2 * * *", "Europe/Berlin", datetime(2026, 10, 24, 12, tzinfo=UTC)
    )
    after_fall = next_run_at("30 2 * * *", "Europe/Berlin", first_fall)

    assert spring == datetime(2026, 3, 29, 1, tzinfo=UTC)
    assert first_fall == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert after_fall == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)
    with pytest.raises(AutomationError) as exc_info:
        next_run_at("0 0 0 * * *", "UTC", datetime.now(UTC))
    assert exc_info.value.code == "automation.scheduleInvalid"


def test_schedule_request_accepts_exactly_one_schedule_kind() -> None:
    once = ScheduleRequest.model_validate_json(
        '{"runAt":"2026-08-21T10:30:00+02:00","enabled":true}'
    )

    assert once.run_at == datetime(2026, 8, 21, 8, 30, tzinfo=UTC)
    with pytest.raises(ValidationError):
        ScheduleRequest.model_validate_json(
            '{"cron":"0 8 * * *","timezone":"UTC",'
            '"runAt":"2026-08-21T10:30:00+02:00"}'
        )
    with pytest.raises(ValidationError):
        ScheduleRequest.model_validate_json('{"enabled":true}')

    recurring = ScheduleRequest.model_validate_json(
        '{"cron":"0 8 * * *","timezone":"Europe/Berlin",'
        '"validUntil":"2026-08-28T08:00:00+02:00"}'
    )
    assert recurring.valid_until == datetime(2026, 8, 28, 6, tzinfo=UTC)
    with pytest.raises(ValidationError):
        ScheduleRequest.model_validate_json(
            '{"runAt":"2026-08-21T10:30:00+02:00",'
            '"validUntil":"2026-08-28T10:30:00+02:00"}'
        )


def test_automation_request_accepts_browser_uuid_and_datetime_values() -> None:
    session_id = uuid4()
    model_id = uuid4()

    request = AutomationRequest.model_validate(
        {
            "name": "Bericht",
            "task": "Erstelle einen Bericht",
            "sessionId": str(session_id),
            "modelId": str(model_id),
            "schedules": [
                {"runAt": "2026-08-21T10:30:00+02:00", "enabled": True}
            ],
        }
    )

    assert request.session_id == session_id
    assert request.model_id == model_id
    assert request.notification_mode == "agent"
    assert request.schedules[0].run_at == datetime(2026, 8, 21, 8, 30, tzinfo=UTC)


def test_manual_request_requires_explicit_bounded_schedules() -> None:
    draft = {"name": "Manual", "task": "Do work"}
    assert AutomationRequest(**draft, schedules=[]).schedules == []
    with pytest.raises(ValidationError):
        AutomationRequest(**draft)
    with pytest.raises(ValidationError):
        AutomationRequest(**draft, schedules=[{"cron": "0 8 * * *", "timezone": "UTC"}] * 51)
    schema = AutomationRequest.model_json_schema()
    assert "schedules" in schema["required"]
    assert schema["properties"]["schedules"]["maxItems"] == 50
    assert schema["properties"]["schedules"].get("minItems", 0) == 0


async def test_manual_automation_is_never_scheduled_but_can_start(monkeypatch) -> None:
    automation = Automation(
        id=uuid4(), user_id=uuid4(), execution_session_id=uuid4(),
        name="Manual", task="Do work", revision=1, enabled=True, schedules=[],
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[automation]))
    assert await AutomationService.enqueue_due(db) == 0
    db.add.assert_not_called()
    statement = str(db.scalars.await_args.args[0])
    assert "EXISTS" in statement and "automation_schedules.next_run_at <=" in statement
    monkeypatch.setattr(AutomationService, "owned", AsyncMock(return_value=automation))
    monkeypatch.setattr(AutomationService, "_snapshot", AsyncMock(return_value={"task": "Do work"}))
    mirror = AsyncMock()
    monkeypatch.setattr(AutomationService, "mirror_agent_runs", mirror)
    db.scalar.return_value = None
    db.get.return_value = None

    def add(run):
        run.id = uuid4()
        run.delivery_attempts = 0

    db.add.side_effect = add
    result = await routes.start_automation(
        automation.id, routes.AutomationRunRequest(expectedRevision=1),
        UserAccount(id=automation.user_id), db,
    )
    assert result["trigger"] == "manual"
    assert result["status"] == "queued"
    assert result["automationRevision"] == 1
    mirror.assert_awaited_once_with(db)
    db.add.assert_called_once()
    assert db.commit.await_count == 2


@pytest.fixture
def automation_api():
    user = UserAccount(id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    app = FastAPI()
    app.include_router(routes.router)
    register_error_handlers(app)
    app.dependency_overrides[get_db_session] = lambda: db
    app.dependency_overrides[require_user] = lambda: user
    with TestClient(app) as client:
        yield client, db, user


@pytest.mark.parametrize("method", ["post", "put"])
def test_manual_api_rejects_archiving_and_omitted_schedules(automation_api, method, monkeypatch):
    client, db, user = automation_api
    automation = Automation(id=uuid4(), user_id=user.id, revision=1, execution_session_id=uuid4())
    db.scalar.return_value = automation
    path = "/automations" if method == "post" else f"/automations/{automation.id}"
    draft = {"name": "Manual", "task": "Do work", "expectedRevision": 1, "sessionId": str(automation.execution_session_id)}
    missing = client.request(method, path, json=draft)
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "validation.required"
    assert missing.json()["error"]["field"] == "schedules"
    invalid = client.request(method, path, json={**draft, "schedules": [], "archiveAfterSuccess": True})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["field"] == "archiveAfterSuccess"
    for field, value in (("triggers", []), ("notificationMode", "invalid")):
        invalid = client.request(method, path, json={**draft, "schedules": [], field: value})
        assert invalid.status_code == 422 and invalid.json()["error"]["field"] == field
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


def test_status_and_list_summary_are_compact_and_batch_active_statuses(automation_api):
    client, db, user = automation_api
    now = datetime(2026, 9, 1, tzinfo=UTC)
    items = [
        Automation(id=uuid4(), user_id=user.id, name="Manual", task="x" * 300,
                   execution_session_id=uuid4(), enabled=True, revision=1, schedules=[]),
        Automation(id=uuid4(), user_id=user.id, name="Paused", task="Task",
                   execution_session_id=uuid4(), enabled=False, revision=2, schedules=[AutomationSchedule(enabled=True, next_run_at=now)]),
    ]
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=items))
    active_rows = MagicMock(all=MagicMock(return_value=[
        (items[0].id, "queued", True), (items[1].id, "waiting_approval", False),
    ]))
    db.execute.side_effect = [
        active_rows,
        MagicMock(all=MagicMock(return_value=[(item.execution_session_id, now) for item in items])),
        MagicMock(all=MagicMock(return_value=[])),
    ]
    db.get.side_effect = AssertionError("Compact reads must not load sessions or results")
    response = client.get("/automations?summary=true")
    assert response.status_code == 200
    payload = response.json()["items"]
    status_keys = {"id", "revision", "enabled", "notificationMode", "scheduleCount", "effectiveState", "lastRun"}
    assert all(set(item) == status_keys | {"name", "taskExcerpt", "executionSessionId", "lastActivityAt"} for item in payload)
    assert [datetime.fromisoformat(item["lastActivityAt"]) for item in payload] == [now, now]
    assert payload[0]["taskExcerpt"] == "x" * 240
    assert payload[0]["scheduleCount"] == 0
    assert payload[0]["effectiveState"] == {
        "enabled": False, "activeRunStatus": "queued", "startBlocked": True, "nextRunAt": None,
    }
    assert payload[1]["effectiveState"] == {
        "enabled": False, "activeRunStatus": "waiting_approval", "startBlocked": False, "nextRunAt": None,
    }
    assert db.execute.await_count == 3
    db.scalars.assert_awaited_once()
    query = db.scalars.await_args.args[0].compile()
    assert user.id in query.params.values()
    assert "chat_sessions.archived_at IS NOT NULL" in str(query) and "NOT (" in str(query)
    assert "chat_sessions.delete_at IS NOT NULL" in str(query)
    active_query = db.execute.await_args_list[0].args[0].compile()
    assert [item.id for item in items] in active_query.params.values()
    assert "definition_snapshot" not in str(active_query)
    db.execute.side_effect = [active_rows, MagicMock(all=MagicMock(return_value=[]))] * len(items)
    for item, summary in zip(items, payload, strict=True):
        db.scalar.return_value = item
        response = client.get(f"/automations/{item.id}/status")
        assert response.status_code == 200
        assert response.json() == {key: summary[key] for key in status_keys}
    db.get.assert_not_awaited()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("archived", [True, False])
def test_status_next_run_requires_effective_schedule(enabled, archived):
    now = datetime(2026, 9, 1, tzinfo=UTC)
    item = Automation(
        id=uuid4(), revision=1, enabled=enabled,
        schedules=[AutomationSchedule(enabled=True, next_run_at=now)],
    )
    state = routes._automation_status(item, None, archived=archived).effective_state
    assert state.enabled == (enabled and not archived)
    assert state.next_run_at == (now if enabled and not archived else None)


@pytest.mark.parametrize("suffix", ["/status", "?includeHistory=false", "/runs?summary=true"])
def test_compact_endpoints_are_owner_bound(automation_api, suffix):
    client, db, user = automation_api
    automation_id = uuid4()
    db.scalar.return_value = None
    response = client.get(f"/automations/{automation_id}{suffix}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "automation.notFound"
    statement = db.scalar.await_args.args[0].compile()
    assert user.id in statement.params.values()
    assert automation_id in statement.params.values()
    assert "automations.user_id =" in str(statement)
    db.get.assert_not_awaited()
    db.scalars.assert_not_awaited()
    db.execute.assert_not_awaited()


def test_detail_history_is_opt_out_and_default_list_stays_full(automation_api):
    client, db, user = automation_api
    item = Automation(
        id=uuid4(), user_id=user.id, name="Manual", task="Do work", enabled=True,
        execution_session_id=uuid4(), revision=1, schedules=[],
    )
    db.get.return_value = ChatSession(id=item.execution_session_id)
    db.execute.return_value = MagicMock(all=MagicMock(return_value=[]))
    db.scalar.return_value = item
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[]))
    light = client.get(f"/automations/{item.id}?includeHistory=false")
    assert light.status_code == 200
    assert "executionHistory" not in light.json()
    assert {"runtime", "task", "schedules"} <= light.json().keys()
    db.scalars.assert_not_awaited()
    full = client.get(f"/automations/{item.id}")
    assert full.json() == {**light.json(), "executionHistory": []}
    db.scalars.assert_awaited_once()
    assert "messages" in str(db.scalars.await_args.args[0])
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[item]))
    listed = client.get("/automations")
    assert listed.status_code == 200
    assert listed.json() == {"items": [light.json()]}


def test_run_summary_skips_snapshots_and_result_lookups_but_full_reads_keep_them(automation_api):
    client, db, user = automation_api
    automation_id = uuid4()
    run = AutomationRun(
        id=uuid4(), automation_id=automation_id, automation_revision=3, status="completed",
        trigger="manual", agent_run_id=uuid4(), definition_snapshot={"task": "Secret"},
        schedule_snapshots=[], delivery_status="not_requested", delivery_attempts=0,
    )
    db.scalar.return_value = Automation(id=automation_id, user_id=user.id)
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[run, run]))
    row = SimpleNamespace(**vars(run), created_at=None, started_at=None, completed_at=None, scheduled_for=None,
                          message_id=None, direct_notification=False, merged=False)
    db.execute.return_value = MagicMock(all=MagicMock(return_value=[row, row]))
    db.get.side_effect = AssertionError("Summary must not look up results")
    response = client.get(f"/automations/{automation_id}/runs?summary=true&page=2&pageSize=1")
    assert response.status_code == 200
    data = response.json()
    assert data["page"] == 2 and data["hasMore"] is True
    assert len(data["items"]) == 1
    assert set(data["items"][0]) == {
        "id", "automationId", "status", "trigger", "automationRevision", "scheduledFor",
        "createdAt", "startedAt", "completedAt", "messageId", "directNotification", "merged",
    }
    db.get.assert_not_awaited()
    db.execute.assert_awaited_once()
    query = db.execute.await_args.args[0].compile()
    assert "automation_runs.definition_snapshot," not in str(query)
    assert "schedule_snapshots" not in str(query)
    assert query.params["param_1"] == 2 and query.params["param_2"] == 1
    message = Message(id=uuid4(), content="Result", role="assistant")
    agent_run = AgentRun(
        id=run.agent_run_id, result_message_id=message.id, agent_profile_id=uuid4()
    )
    db.get.side_effect = [agent_run, message, agent_run, message]
    full = client.get(f"/automations/{automation_id}/runs?pageSize=1")
    assert full.status_code == 200
    item = full.json()["items"][0]
    assert item["result"] == {"messageId": str(message.id), "content": "Result"}
    assert item["agentProfileId"] == str(agent_run.agent_profile_id)
    assert item["definition"] == {"task": "Secret"}
    db.scalar.return_value = run
    single = client.get(f"/automations/{automation_id}/runs/{run.id}")
    assert single.json() == item


def test_one_time_schedule_uses_existing_next_run_at() -> None:
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Erinnerung",
        task="Erinnere mich",
    )
    run_at = datetime(2026, 8, 21, 10, 30, tzinfo=UTC)

    AutomationService.set_schedules(
        automation,
        [{"run_at": run_at, "enabled": True}],
        now=datetime(2026, 8, 20, 12, tzinfo=UTC),
    )

    assert len(automation.schedules) == 1
    assert automation.schedules[0].cron_expression is None
    assert automation.schedules[0].timezone is None
    assert automation.schedules[0].next_run_at == run_at


def test_recurring_schedule_advances_until_inclusive_cutoff() -> None:
    cutoff = datetime(2026, 8, 21, 8, tzinfo=UTC)
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Erinnerung",
        task="Erinnere mich",
    )
    AutomationService.set_schedules(
        automation,
        [
            {
                "cron": "0 8 * * *",
                "timezone": "UTC",
                "valid_until": datetime.fromisoformat("2026-08-21T10:00:00+02:00"),
                "enabled": True,
            }
        ],
        now=datetime(2026, 8, 20, 8, tzinfo=UTC),
    )

    schedule = automation.schedules[0]
    assert schedule.next_run_at == cutoff
    assert schedule.valid_until == cutoff
    assert schedule.enabled is True

    advance_schedule(schedule, cutoff)
    assert schedule.next_run_at == datetime(2026, 8, 22, 8, tzinfo=UTC)
    assert schedule.enabled is False


@pytest.mark.parametrize("manual", [False, True])
async def test_create_attaches_automation_to_existing_session(monkeypatch, manual) -> None:
    db = AsyncMock(spec=AsyncSession)
    session = ChatSession(id=uuid4(), user_id=uuid4(), session_type="chat")
    db.scalar.return_value = None
    monkeypatch.setattr(AutomationService, "normal_session", AsyncMock(return_value=session))

    automation = await AutomationService.create(
        db,
        user_id=session.user_id,
        session_id=session.id,
        name="Erinnerung",
        task="Erinnere mich",
        enabled=True,
        schedules=[] if manual else [
            {
                "run_at": datetime(2026, 8, 21, 10, 30, tzinfo=UTC),
                "enabled": True,
            }
        ],
        now=datetime(2026, 8, 20, 12, tzinfo=UTC),
    )

    assert automation.execution_session_id == session.id
    db.add.assert_called_once_with(automation)
    assert any(tab["app_id"] == "automation" for tab in session.control_center["tabs"])
    assert len(automation.schedules) == (0 if manual else 1)


async def test_session_context_and_last_run_use_owned_definitions_and_actual_executions(request) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            async with AsyncSession(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                owner = UserAccount(id=uuid4(), username=f"automation-{uuid4()}", password_hash="hash")
                other = UserAccount(id=uuid4(), username=f"automation-{uuid4()}", password_hash="hash")
                db.add_all([owner, other])
                await db.flush()
                session = ChatSession(user_id=owner.id, title="Check")
                sibling = ChatSession(user_id=owner.id, title="Other check", trust_level="private")
                db.add_all([session, sibling])
                await db.flush()
                automation = Automation(user_id=owner.id, execution_session_id=session.id, name="Check", task="Watch the job", enabled=False, schedules=[])
                db.add_all([
                    automation,
                    Automation(user_id=owner.id, execution_session_id=sibling.id, name="Sibling", task="Other job"),
                    Automation(user_id=other.id, execution_session_id=session.id, name="Foreign", task="Private job"),
                ])
                await db.flush()
                now = datetime.now(UTC)
                message = Message(session_id=session.id, role="assistant", content="Failed")
                db.add(message)
                await db.flush()
                agent_run = AgentRun(session_id=session.id, status="failed", created_at=now, completed_at=now, result_message_id=message.id)
                db.add(agent_run)
                await db.flush()
                run = AutomationRun(automation_id=automation.id, automation_revision=1, trigger="manual", status="running", definition_snapshot={}, started_at=now, agent_run_id=agent_run.id)
                db.add_all([run, AutomationRun(automation_id=automation.id, automation_revision=1, trigger="scheduled", status="skipped", definition_snapshot={}, created_at=now + timedelta(seconds=1))])
                await db.flush()
                definitions = await AutomationService.session_definitions(db, session)
                automation.schedules = [AutomationSchedule(enabled=True, next_run_at=now),
                                        AutomationSchedule(enabled=False, next_run_at=now - timedelta(hours=1))]
                automation.enabled = True
                await db.flush()
                scheduled, = await AutomationService.session_definitions(db, session)
                assert (scheduled["scheduleCount"], scheduled["nextRunAt"]) == (2, now.isoformat())
                context = SimpleNamespace(db=db, session=session, model_trust_level=TrustLevel.PRIVATE,
                                          ask=AsyncMock(return_value=PermissionDecision.ALLOW))
                local = json.loads((await _list_automations(ListAutomationsArguments(), context)).content)
                all_owned = json.loads((await _list_automations(ListAutomationsArguments(scope="all"), context)).content)
                assert ([item["name"] for item in local["automations"]], sorted(item["name"] for item in all_owned["automations"])) == (["Check"], ["Check", "Sibling"])
                context.model_trust_level = TrustLevel.PUBLIC
                context.ask_handler = AsyncMock(return_value=PermissionDecision.ASK)
                visible = json.loads((await _list_automations(ListAutomationsArguments(scope="all", limit=1), context)).content)
                assert visible == {**local, "limit": 1}
                last = (await routes._last_runs(db, [automation.id]))[automation.id]
                assert (
                    [(item["name"], item["task"], item["enabled"], item["nextRunAt"]) for item in definitions],
                    last.status, last.started_at, last.message_id,
                ) == ([("Check", "Watch the job", False, None)], "failed", now, message.id)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("manual", [False, True])
async def test_replace_deletes_existing_schedules_before_inserting_replacements(
    monkeypatch, manual,
) -> None:
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
        revision=1,
    )
    automation.schedules = [
        AutomationSchedule(
            id=uuid4(),
            cron_expression="0 8 * * *",
            timezone="UTC",
            enabled=True,
            next_run_at=datetime(2026, 8, 21, 8, tzinfo=UTC),
        )
    ]
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = ChatSession(
        id=automation.execution_session_id,
        user_id=automation.user_id,
        session_type="automation",
    )
    db.scalar.return_value = None
    schedule_snapshots = []

    async def flush() -> None:
        schedule_snapshots.append(
            [(item.cron_expression, item.timezone) for item in automation.schedules]
        )

    db.flush.side_effect = flush

    await AutomationService.replace(
        db,
        automation,
        expected_revision=1,
        name=automation.name,
        task=automation.task,
        enabled=True,
        schedules=[] if manual else [{"cron": "0 8 * * *", "timezone": "UTC", "enabled": True}],
        now=datetime(2026, 8, 20, 12, tzinfo=UTC),
    )

    assert schedule_snapshots == [[], [] if manual else [("0 8 * * *", "UTC")]]
    assert automation.revision == 2
    db.refresh.assert_awaited_once_with(automation, attribute_names=["updated_at"])


def test_runtime_snapshot_contains_only_validated_session_binding() -> None:
    agent_profile_id = uuid4()
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        preferred_execution_agent_id=uuid4(),
        current_directory="/advertised/project",
        agent_profile_id=agent_profile_id,
    )

    snapshot = runtime_snapshot(session)

    assert snapshot["preferredExecutionAgentId"] == str(
        session.preferred_execution_agent_id
    )
    assert snapshot["currentDirectory"] == "/advertised/project"
    assert snapshot["agentProfileId"] == str(agent_profile_id)
    assert "workspacePath" not in snapshot


async def test_due_schedules_are_bundled_into_one_skipped_run() -> None:
    now = datetime(2026, 8, 18, 12, tzinfo=UTC)
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
        revision=4,
        enabled=True,
    )
    automation.schedules = [
        AutomationSchedule(
            id=uuid4(),
            cron_expression="0 * * * *",
            timezone="UTC",
            enabled=True,
            next_run_at=now,
            valid_until=now,
        ),
        AutomationSchedule(
            id=uuid4(),
            cron_expression="0 12 * * *",
            timezone="UTC",
            enabled=True,
            next_run_at=now,
        ),
    ]
    execution_session = ChatSession(
        id=automation.execution_session_id,
        user_id=automation.user_id,
        session_type="automation",
        model_config_id=uuid4(),
    )
    rows = MagicMock()
    rows.all.return_value = [automation]
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = rows
    db.scalar.side_effect = [uuid4(), None]
    db.get.return_value = execution_session

    count = await AutomationService.enqueue_due(db, now=now)

    run = db.add.call_args.args[0]
    assert count == 1
    assert run.status == "skipped"
    assert run.error_code == "automation.alreadyRunning"
    assert len(run.schedule_snapshots) == 2
    assert run.schedule_snapshots[0]["validUntil"] == now.isoformat()
    assert automation.schedules[0].enabled is False
    assert automation.schedules[1].enabled is True
    assert all(schedule.next_run_at > now for schedule in automation.schedules)
    db.commit.assert_awaited_once()


async def test_missing_context_fails_only_its_due_run(monkeypatch) -> None:
    now = datetime(2026, 8, 18, 12, tzinfo=UTC)
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
        revision=1,
        enabled=True,
    )
    schedule = AutomationSchedule(
        id=uuid4(),
        cron_expression="0 * * * *",
        timezone="UTC",
        enabled=True,
        next_run_at=now,
    )
    automation.schedules = [schedule]
    rows = MagicMock()
    rows.all.return_value = [automation]
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = rows
    db.scalar.return_value = None
    monkeypatch.setattr(
        AutomationService,
        "_snapshot",
        AsyncMock(side_effect=AutomationError("automation.executionSessionMissing")),
    )

    assert await AutomationService.enqueue_due(db, now=now) == 1

    run = next(call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], AutomationRun))
    assert run.status == "queued"
    assert run.definition_snapshot["errorCode"] == "automation.executionSessionMissing"
    assert schedule.next_run_at > now
    db.commit.assert_awaited_once()


async def test_due_one_time_schedule_is_enqueued_once_and_disabled() -> None:
    now = datetime(2026, 8, 20, 12, tzinfo=UTC)
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Erinnerung",
        task="Erinnere mich",
        revision=1,
        enabled=True,
    )
    schedule = AutomationSchedule(
        id=uuid4(),
        cron_expression=None,
        timezone=None,
        enabled=True,
        next_run_at=now,
    )
    automation.schedules = [schedule]
    execution_session = ChatSession(
        id=automation.execution_session_id,
        user_id=automation.user_id,
        session_type="automation",
        model_config_id=uuid4(),
    )
    rows = MagicMock()
    rows.all.return_value = [automation]
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = rows
    db.scalar.return_value = None
    db.get.return_value = execution_session

    first = await AutomationService.enqueue_due(db, now=now)
    second = await AutomationService.enqueue_due(db, now=now)

    run = db.add.call_args.args[0]
    assert first == 1
    assert second == 0
    assert schedule.enabled is False
    assert run.status == "queued"
    assert run.schedule_snapshots == [
        {
            "id": str(schedule.id),
            "cron": None,
            "timezone": None,
            "runAt": now.isoformat(),
            "scheduledFor": now.isoformat(),
        }
    ]
    db.add.assert_called_once()

    with pytest.raises(AutomationError, match="automation.scheduleInvalid"):
        AutomationService.set_schedules(automation, [{"run_at": now, "enabled": True}], now=now)
    AutomationService.set_schedules(automation, [{"run_at": now, "enabled": False}], now=now)


async def test_recovery_disables_missed_one_time_schedule() -> None:
    schedule = AutomationSchedule(
        id=uuid4(),
        automation_id=uuid4(),
        cron_expression=None,
        timezone=None,
        enabled=True,
        next_run_at=datetime(2026, 8, 19, 12, tzinfo=UTC),
    )
    rows = MagicMock()
    rows.all.return_value = [schedule]
    active_runs = MagicMock()
    active_runs.all.return_value = []
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = active_runs
    db.scalars.return_value = rows

    await AutomationService.recover(db)

    assert schedule.enabled is False
    db.commit.assert_awaited()


async def test_manual_enqueue_rejects_a_changed_revision(monkeypatch) -> None:
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
        revision=2,
    )
    monkeypatch.setattr(
        AutomationService, "owned", AsyncMock(return_value=automation)
    )
    db = AsyncMock(spec=AsyncSession)

    with pytest.raises(AutomationError) as exc_info:
        await AutomationService.enqueue_manual(
            db,
            automation.id,
            automation.user_id,
            expected_revision=1,
        )

    assert exc_info.value.code == "automation.changed"
    assert exc_info.value.params == {"currentRevision": 2}
    db.add.assert_not_called()


async def test_completed_scheduled_one_time_run_retains_automation(monkeypatch) -> None:
    completed_at = datetime(2026, 8, 20, 14, 20, tzinfo=UTC)
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Erinnerung",
        task="Erinnere mich",
        revision=2,
    )
    agent_run = AgentRun(
        id=uuid4(),
        session_id=automation.execution_session_id,
        status="completed",
        completed_at=completed_at,
    )
    run = AutomationRun(
        id=uuid4(),
        automation_id=automation.id,
        automation_revision=2,
        trigger="scheduled",
        status="running",
        schedule_snapshots=[{"cron": None, "runAt": completed_at.isoformat()}],
        definition_snapshot={},
        agent_run_id=agent_run.id,
        delivery_status="pending",
    )
    rows = MagicMock()
    rows.all.return_value = [(run, automation, agent_run)]
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = rows

    changed = await AutomationService.mirror_agent_runs(db)

    assert changed == 1
    assert run.status == "completed"
    db.delete.assert_not_awaited()
    db.commit.assert_awaited_once()


def test_session_delete_impact_changes_with_linked_automation_revision() -> None:
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
        revision=1,
    )

    original = automation_impact_token([automation])
    automation.revision = 2

    assert automation_impact_token([automation]) != original


@pytest.mark.parametrize("busy", [False, True])
async def test_start_failure_is_visible_in_the_session(busy) -> None:
    run = AutomationRun(
        id=uuid4(),
        automation_id=uuid4(),
        automation_revision=1,
        trigger="manual",
        status="queued",
        definition_snapshot={},
        delivery_status="pending",
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [run, Automation(id=run.automation_id, execution_session_id=uuid4(), task="Task")]
    db.scalar.side_effect = [ChatSession(id=uuid4()), False, uuid4() if busy else None, None, None]

    await AutomationService._fail_start(db, run.id, "automation.snapshotInvalid")

    assert run.status == "failed"
    if busy:
        db.add.assert_not_called()
    else:
        assert db.add.call_args.args[0].error_code == "automation.snapshotInvalid"
        source, failed = db.add_all.call_args.args[0]
        assert source.provider_data["_matoloop"]["requestId"] == str(failed.id)
    db.commit.assert_awaited_once()


def test_notification_exposes_automation_run_target() -> None:
    automation = Automation(
        id=uuid4(),
        user_id=uuid4(),
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle einen Bericht",
    )
    run = AutomationRun(
        id=uuid4(),
        automation_id=automation.id,
        automation_revision=1,
        trigger="manual",
        status="completed",
        definition_snapshot={},
        automation=automation,
    )
    notification = Notification(
        id=uuid4(),
        user_id=automation.user_id,
        automation_run_id=run.id,
        automation_run=run,
        kind="automation.completed",
        title="Automation abgeschlossen",
        deduplication_key=f"automation-run:{run.id}:completed",
        created_at=datetime.now(UTC),
    )

    payload = _notification_payload(notification).model_dump(mode="json", by_alias=True)

    assert payload["target"] == {
        "type": "automationRun",
        "automationId": str(automation.id),
        "runId": str(run.id),
    }


async def test_delete_automation_keeps_session_and_its_running_agent(monkeypatch):
    automation = Automation(id=uuid4(), user_id=uuid4(), execution_session_id=uuid4(), revision=1)
    monkeypatch.setattr(AutomationService, "owned", AsyncMock(return_value=automation))
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    await AutomationService.delete(db, automation.id, automation.user_id, expected_revision=1)
    db.delete.assert_awaited_once_with(automation)


async def test_create_supports_multiple_automations_in_the_same_session(monkeypatch):
    session = ChatSession(id=uuid4(), user_id=uuid4())
    monkeypatch.setattr(AutomationService, "normal_session", AsyncMock(return_value=session))
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = uuid4()
    created = [await AutomationService.create(db, user_id=session.user_id, session_id=session.id,
        name=name, task="Work", enabled=True, schedules=[]) for name in ("Daily", "Weekly")]
    assert [item.execution_session_id for item in created] == [session.id, session.id]


@pytest.mark.parametrize("code", ["session.runAlreadyActive", "voice.busy"])
async def test_busy_session_start_remains_queued(monkeypatch, code):
    from mato_loop_backend.agent.run_contracts import AgentRunError
    from mato_loop_backend.agent.runtime import AgentRuntime

    automation = Automation(id=uuid4(), user_id=uuid4(), execution_session_id=uuid4())
    run = AutomationRun(id=uuid4(), automation_id=automation.id, status="queued", definition_snapshot={"task": "Task"})
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [run, None]
    db.get.side_effect = [automation, ChatSession(id=automation.execution_session_id)]
    monkeypatch.setattr(AgentRuntime, "start", AsyncMock(side_effect=AgentRunError(code)))
    await AutomationService.process_next(db)
    assert run.status == "queued"


def test_create_cannot_bind_a_foreign_session(automation_api):
    client, db, _user = automation_api
    db.scalar.return_value = None
    response = client.post('/automations', json={
        'sessionId': str(uuid4()), 'name': 'Task', 'task': 'Work', 'schedules': [],
    })
    assert response.status_code == 404


@pytest.mark.parametrize("explicit", [False, True])
async def test_automation_model_is_run_local_and_null_tracks_session(monkeypatch, explicit):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.settings import AiSettings
    from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig

    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="automation")
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    session = ChatSession(id=uuid4(), user_id=uuid4(), model_config_id=uuid4(), agent_profile_id=uuid4())
    automation = Automation(id=uuid4(), user_id=session.user_id, execution_session_id=session.id, model_id=model.id if explicit else None, name="Task", task="Work")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    db.get.return_value = session
    automation.notification_mode = "always"
    snapshot = await AutomationService._snapshot(db, automation)
    automation.notification_mode = "errors_only"
    session.model_config_id = uuid4()
    current_model_id = session.model_config_id
    run = AutomationRun(id=uuid4(), automation_id=automation.id, definition_snapshot=snapshot)
    db.scalar.side_effect = [run, None]
    db.get.side_effect = [automation, session]
    start = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "start", start)

    await AutomationService.process_next(db)

    assert start.await_args.kwargs["automation_run"].definition_snapshot["notificationMode"] == "always"
    assert (start.await_args.kwargs["model_id_override"], session.model_config_id,
            run.definition_snapshot["runtime"]["modelId"]) == (
        model.id if explicit else None, current_model_id, str(model.id if explicit else current_model_id),
    )


@pytest.mark.parametrize("method", ["post", "put"])
@pytest.mark.parametrize("explicit", [False, True])
def test_automation_api_passes_nullable_model_to_shared_service(automation_api, monkeypatch, method, explicit):
    client, db, user = automation_api
    model_id = uuid4() if explicit else None
    automation = Automation(id=uuid4(), user_id=user.id, execution_session_id=uuid4(), revision=1)
    monkeypatch.setattr(AutomationService, "owned", AsyncMock(return_value=automation))
    service = AsyncMock(return_value=automation)
    monkeypatch.setattr(AutomationService, "create" if method == "post" else "replace", service)
    monkeypatch.setattr(routes, "_automation_payload", AsyncMock(return_value={"modelId": str(model_id) if model_id else None}))

    response = client.request(method, "/automations" if method == "post" else f"/automations/{automation.id}", json={
        "name": "Task", "task": "Work", "sessionId": str(automation.execution_session_id),
        "expectedRevision": 1, "schedules": [], "modelId": str(model_id) if model_id else None,
        "notificationMode": "errors_only",
    })

    assert (response.status_code, service.await_args.kwargs["model_id"]) == (201 if method == "post" else 200, model_id)
    assert service.await_args.kwargs["notification_mode"] == "errors_only"


@pytest.mark.parametrize("unavailable", ["deleted", "disabled", "provider", "tools", "capability"])
async def test_automation_model_validation_rejects_unavailable_models(monkeypatch, unavailable):
    from mato_loop_backend.settings import AiSettings
    from mato_loop_backend.settings.models import LlmProviderConfig, ModelCapability, ModelConfig

    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible", enabled=unavailable != "provider")
    model = ModelConfig(provider_id=provider.id, model_id="automation", enabled=unavailable != "disabled", supports_tools=unavailable != "tools")
    if unavailable == "capability":
        model.capabilities = [ModelCapability.IMAGE_GENERATION]
    ai = AiSettings(providers=[provider], models=[] if unavailable == "deleted" else [model])
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=ai))

    with pytest.raises(AutomationError) as error:
        await AutomationService.validate_model(AsyncMock(spec=AsyncSession), uuid4(), model.id)

    assert (error.value.code, error.value.field) == ("session.modelUnavailable", "modelId")


async def test_can_disable_automation_with_unchanged_unavailable_model(monkeypatch):
    from mato_loop_backend.settings import AiSettings

    automation = Automation(
        id=uuid4(), user_id=uuid4(), execution_session_id=uuid4(), model_id=uuid4(),
        name="Task", task="Work", revision=1, enabled=True,
    )
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=AiSettings()))

    await AutomationService.replace(
        AsyncMock(spec=AsyncSession), automation, expected_revision=1,
        name=automation.name, task=automation.task, enabled=False,
        schedules=[], model_id=automation.model_id,
    )

    assert automation.enabled is False


async def test_manual_start_requires_reselection_after_private_model_removal(monkeypatch):
    automation = Automation(id=uuid4(), user_id=uuid4(), model_reselection_required=True)
    monkeypatch.setattr(AutomationService, "owned", AsyncMock(return_value=automation))

    with pytest.raises(AutomationError, match="session.modelSelectionRequired"):
        await AutomationService.enqueue_manual(AsyncMock(spec=AsyncSession), automation.id, automation.user_id)


async def test_unavailable_automation_override_fails_without_starting_runtime(monkeypatch):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.settings import AiSettings

    automation = Automation(id=uuid4(), user_id=uuid4(), execution_session_id=uuid4())
    run = AutomationRun(id=uuid4(), automation_id=automation.id, definition_snapshot={"task": "Work", "modelId": str(uuid4())})
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [run, None]
    db.get.side_effect = [automation, ChatSession(id=automation.execution_session_id, user_id=uuid4())]
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=AiSettings()))
    start, fail = AsyncMock(), AsyncMock()
    monkeypatch.setattr(AgentRuntime, "start", start)
    monkeypatch.setattr(AutomationService, "_fail_start", fail)

    await AutomationService.process_next(db)

    assert (start.await_count, fail.await_args.args) == (0, (db, run.id, "session.modelUnavailable"))

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

import mato_loop_backend.diagnostics.service as diagnostics_service
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.models import DiagnosticEvent, UserAccount
from mato_loop_backend.settings import GeneralSettings, SettingsStore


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

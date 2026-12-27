import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import ForeignKey, create_engine, delete, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, load_only, mapped_column
from sqlalchemy.pool import NullPool
from starlette.requests import ClientDisconnect

from mato_loop_backend.api.routes.events import router
from mato_loop_backend.change_events import (
    MAX_BATCH_CHANGES,
    ChangeBatch,
    ChangeDelivery,
    ChangeEventBroker,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db import changes
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.security import require_user


async def sse_response(route, user_id, cursor=None):
    query = b"" if cursor is None else f"cursor={cursor}".encode()
    request = Request({"type": "http", "headers": [], "query_string": query})
    return await route.stream_changes(request, SimpleNamespace(id=user_id, is_admin=False), AsyncMock())


def sse_hints(frame):
    return json.loads(next(line.removeprefix("data: ") for line in frame.splitlines() if line.startswith("data: ")))


async def test_update_target_does_not_checkpoint_the_initial_reconciliation(monkeypatch):
    from mato_loop_backend.api.routes import events
    from mato_loop_backend.execution.maintenance import InstallationTarget

    target = InstallationTarget(revision="b" * 40, version="2026-10-08-bbbbbbbb")
    monkeypatch.setattr(events, "installation_target", {"desktop": target}.__getitem__)
    request = Request({"type": "http", "headers": [], "query_string": b"update=desktop"})
    response = await events.stream_changes(request, SimpleNamespace(id=uuid4(), is_admin=False), AsyncMock())
    async with aclosing(response.body_iterator) as stream:
        assert await anext(stream) == f"event: update-target\ndata: {json.dumps(target.model_dump())}\n\n"
        assert (await anext(stream)).startswith("id: ")


class Base(DeclarativeBase):
    pass


class Owner(Base):
    __tablename__ = "owners"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID]
    project_id: Mapped[UUID | None]


class Child(Base):
    __tablename__ = "children"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"))


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(changes, "_sources", lambda: {
        Owner: ("projects", Owner, "id"), Child: ("messages", Owner, "owner_id"),
    })
    with changes.ChangeTrackingSession(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


async def test_compaction_activity_snapshot_and_updates_stay_owner_scoped(monkeypatch):
    from mato_loop_backend.agent import background_compaction
    from mato_loop_backend.agent.projection import SummaryResult
    from mato_loop_backend.api.routes import events

    broker = ChangeEventBroker()
    registry = background_compaction.BackgroundCompactions()
    monkeypatch.setattr(registry, "save", AsyncMock())
    monkeypatch.setattr(background_compaction, "change_events", broker)
    monkeypatch.setattr(events, "change_events", broker)
    monkeypatch.setattr(events, "background_compactions", registry)
    scope, other = (uuid4(), uuid4()), (uuid4(), uuid4())
    pending = asyncio.Event()

    async def summarize():
        await pending.wait()
        return SummaryResult("Merged summary", None)

    for key in (scope, other):
        registry.start(key, background_compaction.CompactionDraft(uuid4(), uuid4(), None, "source", set()), summarize)
    try:
        response = await sse_response(events, scope[0])
        async with aclosing(response.body_iterator) as stream:
            async def previews():
                return sse_hints(await asyncio.wait_for(anext(stream), 2))[0]["backgroundCompactions"]

            session = str(scope[1])
            assert await previews() == {session: {"content": "", "ready": False}}
            registry.update(scope, registry.drafts[scope].task, "Partial")
            assert await previews() == {session: {"content": "Partial", "ready": False}}
            pending.set()
            assert await previews() == {session: None}
    finally:
        await registry.shutdown()


async def test_changes_are_coalesced_and_isolated_by_owner():
    broker = ChangeEventBroker()
    alice, bob, session_id = uuid4(), uuid4(), uuid4()
    async with aclosing(broker.subscribe(alice)) as first, aclosing(broker.subscribe(bob)) as second:
        assert (await anext(first)).changes == (await anext(second)).changes == {("all", None)}
        broker.publish(alice, {("sessions", session_id)})
        broker.publish(alice, {("permissions", session_id)})
        broker.publish(bob, {("notifications", None)})
        assert ((await anext(first)).changes, (await anext(second)).changes) == (
            {("sessions", session_id), ("permissions", session_id)}, {("notifications", None)},
        )


async def test_reconnect_replays_scoped_changes_while_disconnected_until_history_is_lost():
    broker = ChangeEventBroker(replay_size=2)
    alice, bob, target = uuid4(), uuid4(), uuid4()
    async with aclosing(broker.subscribe(alice)) as stream:
        initial = await anext(stream)
        assert initial.changes == {("all", None)}
    broker.publish(alice, {("messages", target)})
    broker.publish(bob, {("permissions", target)})
    broker.publish(None, {("notifications", None)})
    async with aclosing(broker.subscribe(alice, initial.cursor)) as stream:
        replayed = await anext(stream)
        assert replayed.changes == {("messages", target), ("notifications", None)}
    async with aclosing(broker.subscribe(alice, replayed.cursor)) as stream:
        assert not (await anext(stream)).changes

    broker.publish(alice, {("questions", None)})
    async with aclosing(broker.subscribe(alice, initial.cursor)) as stale:
        assert (await anext(stale)).changes == {("all", None)}
    async with aclosing(broker.subscribe(bob, replayed.cursor)) as foreign:
        assert (await anext(foreign)).changes == {("all", None)}
    async with aclosing(ChangeEventBroker().subscribe(alice, replayed.cursor)) as restarted:
        assert (await anext(restarted)).changes == {("all", None)}


async def test_reconnect_keeps_large_retained_batches_scoped():
    broker = ChangeEventBroker()
    owner = uuid4()
    async with aclosing(broker.subscribe(owner)) as stream:
        cursor = (await anext(stream)).cursor
    changes = {("messages", uuid4()) for _ in range(MAX_BATCH_CHANGES + 1)}
    broker.publish(owner, changes)
    async with aclosing(broker.subscribe(owner, cursor)) as stream:
        first, second = (await anext(stream)).changes, (await anext(stream)).changes
        assert first | second == changes


async def test_connected_streams_share_one_projection_until_last_disconnect(monkeypatch):
    from mato_loop_backend.api.routes import events as route

    broker = ChangeEventBroker()
    monkeypatch.setattr(route, "change_events", broker)
    user_id = uuid4()
    stopped = asyncio.Event()

    async def stalled_projection(*_args):
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    load = AsyncMock(side_effect=stalled_projection)
    monkeypatch.setattr(route, "change_summaries", load)
    first, second = [await sse_response(route, user_id) for _ in range(2)]
    async with aclosing(first.body_iterator) as stream, aclosing(second.body_iterator) as other:
        await anext(stream)
        await anext(other)
        changes = {("sessions", uuid4()) for _ in range(6)} | {("notifications", None)}
        broker.publish(user_id, changes)
        for reader in (stream, other):
            assert "notifications" in await asyncio.wait_for(anext(reader), 1)
        await stream.aclose()
        assert not stopped.is_set()
        load.assert_awaited_once_with(user_id, changes)

        # A broken transport can fail while sending a fast hint, outside the generator.
        broker.publish(user_id, {("approvals", None)})

        async def send(message):
            if message["type"] == "http.response.body":
                raise OSError("connection closed")

        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(second({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), send), 1)
        assert stopped.is_set()


async def test_stalled_status_projection_falls_back_to_hints(monkeypatch):
    from mato_loop_backend.api.routes import events as route

    async def stall(*_args):
        await asyncio.Future()

    monkeypatch.setattr(route, "change_summaries", stall)
    monkeypatch.setattr(route, "asyncio", SimpleNamespace(timeout=lambda _seconds: asyncio.timeout(0)))
    assert await route._load_summaries(uuid4(), ChangeBatch({("sessions", uuid4())})) == ({}, {})


def test_workspace_update_does_not_invalidate_every_resource(monkeypatch):
    from sqlalchemy.orm import make_transient_to_detached

    from mato_loop_backend.models import SettingRecord

    user_id = uuid4()
    item = SettingRecord(id=uuid4(), key="user-preferences", user_id=user_id, data={"session_tabs": []})
    make_transient_to_detached(item)
    with changes.ChangeTrackingSession() as session:
        session.add(item)
        item.data = {"session_tabs": [{"last_used_at": 10}]}
        publish = Mock()
        monkeypatch.setattr(changes.change_events, "publish", publish)
        changes._collect_changes(session, None, None)
        changes._publish_changes(session)
        publish.assert_called_once_with(user_id, {("workspace", None)})


def test_flush_and_rollback_do_not_publish_uncommitted_changes(db, monkeypatch):
    publish = Mock()
    monkeypatch.setattr(changes.change_events, "publish", publish)
    user_id = uuid4()
    db.add(Owner(user_id=user_id))
    db.flush()
    publish.assert_not_called()
    db.rollback()
    db.commit()
    publish.assert_not_called()
    db.add(Owner(user_id=user_id))
    db.commit()
    publish.assert_called_once_with(user_id, {("projects", None)})


def test_nested_rollback_drops_only_its_changes(db, monkeypatch):
    publish = Mock()
    monkeypatch.setattr(changes.change_events, "publish", publish)
    owner, session_id = uuid4(), uuid4()
    with db.begin():
        changes.record_change(db, owner, "voice_tasks", session_id)
        with pytest.raises(ValueError), db.begin_nested():
            changes.record_change(db, owner, "tbs_desk", session_id)
            raise ValueError("rollback savepoint")
    publish.assert_called_once_with(owner, {("voice_tasks", session_id)})


def test_push_sync_only_after_committed_notification_removal(db, monkeypatch):
    from mato_loop_backend.notifications import NotificationService

    owner = Owner(user_id=uuid4())
    db.add(owner)
    db.commit()
    monkeypatch.setattr(changes, "_sources", lambda: {Owner: ("notifications", Owner, "id")})
    sync = Mock()
    monkeypatch.setattr(NotificationService, "schedule_push_sync", sync)
    user_id = owner.user_id
    db.execute(delete(Owner))
    db.rollback()
    db.execute(delete(Owner))
    sync.assert_not_called()
    db.commit()
    sync.assert_called_once_with(user_id)


@pytest.mark.parametrize("operation", [update, delete])
def test_bulk_writes_resolve_the_affected_owner(db, monkeypatch, operation):
    owner = Owner(user_id=uuid4())
    db.add(owner)
    db.flush()
    child = Child(owner_id=owner.id)
    db.add(child)
    db.commit()
    publish = Mock()
    monkeypatch.setattr(changes.change_events, "publish", publish)
    statement = operation(Child).where(Child.id == child.id)
    if operation is update:
        statement = statement.values(owner_id=owner.id)
    db.execute(statement)
    publish.assert_not_called()
    db.commit()
    publish.assert_called_once_with(owner.user_id, {("messages", None)})


@pytest.mark.parametrize("bulk", [False, True])
def test_session_move_invalidates_uncached_source_and_destination_only_after_commit(db, monkeypatch, bulk):
    from mato_loop_backend import models

    monkeypatch.setattr(models, "ChatSession", Owner)
    monkeypatch.setattr(changes, "_sources", lambda: {Owner: ("sessions", Owner, "id")})
    user_id, source_id, destination_id = uuid4(), uuid4(), uuid4()
    item = Owner(user_id=user_id, project_id=source_id)
    db.add_all([item, Owner(user_id=uuid4(), project_id=uuid4())])
    db.commit()
    session_id = item.id
    db.expunge_all()
    item = db.get(Owner, session_id, options=[load_only(Owner.id, Owner.user_id)])
    publish = Mock()
    monkeypatch.setattr(changes.change_events, "publish", publish)
    if bulk:
        db.execute(update(Owner).where(Owner.id == session_id).values(project_id=destination_id))
    else:
        item.project_id = destination_id
    db.flush()
    publish.assert_not_called()
    db.rollback()
    db.commit()
    publish.assert_not_called()
    if bulk:
        db.execute(update(Owner).where(Owner.id == session_id).values(project_id=destination_id))
    else:
        item.project_id = destination_id
    db.commit()
    publish.assert_called_once_with(user_id, {
        ("sessions", session_id), ("project_summaries", source_id), ("project_summaries", destination_id),
    })


async def test_stream_requires_authentication_and_subscribes_only_to_the_current_owner(monkeypatch):
    app = FastAPI()
    app.include_router(router)
    db = AsyncMock()

    async def get_db():
        yield db

    app.dependency_overrides[get_db_session] = get_db
    user_id, project_id, session_id = uuid4(), uuid4(), uuid4()
    subscribe = Mock()
    summary = {"id": str(session_id), "hasUnreadMessages": True, "activeRunStatus": None}
    project = {"id": str(project_id), "hasUnreadMessages": True, "sessionCount": 1}
    projection = AsyncMock(return_value=({str(session_id): summary}, {str(project_id): project}))

    async def stream(owner_id, cursor, *, is_admin):
        subscribe(owner_id, cursor, is_admin=is_admin)
        yield ChangeDelivery(ChangeBatch({("all", None)}), "initial")
        yield ChangeDelivery(ChangeBatch({
            ("voice_tasks", session_id), ("coding_executions", project_id), ("execution_agent_status", None),
            ("voice_request", uuid4()), ("voice_progress", session_id), ("voice_result", uuid4()),
            ("provider_quota", session_id), ("shared_provider_quota", uuid4()),
        }), "other")
        yield ChangeDelivery(ChangeBatch({("project_summaries", project_id), ("messages", session_id)}), "summary")

    monkeypatch.setattr("mato_loop_backend.api.routes.events.change_events.subscribe", stream)
    monkeypatch.setattr("mato_loop_backend.api.routes.events.change_summaries", projection)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/events")).status_code == 401
        app.dependency_overrides[require_user] = lambda: SimpleNamespace(id=user_id, is_admin=False)
        response = await client.get("/events?cursor=probe", headers={"Last-Event-ID": "resume"})
    subscribe.assert_called_once_with(user_id, "resume", is_admin=False)
    assert response.status_code == 200
    assert '"resource": "all"' in response.text
    payload = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]
    assert {row["resource"]: row for row in payload[1]} == {
        "voice_tasks": {"resource": "voice_tasks", "sessionId": str(session_id)},
        "coding_executions": {"resource": "coding_executions", "projectId": str(project_id)},
        "execution_agent_status": {"resource": "execution_agent_status"},
        "provider_quota": {"resource": "provider_quota", "providerId": str(session_id)},
    }
    assert {row["resource"]: row for row in payload[-1]} == {
        "project_summaries": {"resource": "project_summaries", "projectId": str(project_id), "summary": project},
        "messages": {"resource": "messages", "sessionId": str(session_id), "summary": summary},
    }
    projection.assert_awaited_once_with(user_id, {("project_summaries", project_id), ("messages", session_id)})


async def test_notification_passes_stalled_projection_without_skipping_replay(monkeypatch):
    from mato_loop_backend.api.routes import events as route

    broker = ChangeEventBroker()
    monkeypatch.setattr(route, "change_events", broker)
    user_id, session_id = uuid4(), uuid4()
    started, finish = asyncio.Event(), asyncio.Event()
    summary = {"id": str(session_id)}

    async def project(*_args):
        started.set()
        await finish.wait()
        return {str(session_id): summary}, {}

    monkeypatch.setattr(route, "change_summaries", project)
    try:
        async with aclosing((await sse_response(route, user_id)).body_iterator) as stream:
            initial = await anext(stream)
            cursor = initial.splitlines()[0].removeprefix("id: ")
            broker.publish(user_id, {("messages", session_id)})
            pending = asyncio.create_task(anext(stream))
            await asyncio.wait_for(started.wait(), 1)
            broker.publish(user_id, {("notifications", None)})
            immediate = await asyncio.wait_for(pending, 1)
            assert immediate.startswith("event: changed\n") and "notifications" in immediate
        # If the stream dies before enrichment there must still be a scoped replay for both hints.
        async with aclosing((await sse_response(route, user_id, cursor)).body_iterator) as stream:
            immediate = await asyncio.wait_for(anext(stream), 1)
            assert immediate.startswith("event: changed\n") and "notifications" in immediate
            finish.set()
            enriched = await asyncio.wait_for(anext(stream), 1)
            assert enriched.startswith("id: ") and '"summary": ' in enriched and str(session_id) in enriched
    finally:
        finish.set()


@pytest.mark.parametrize("fallback", ["reset", "overflow"])
async def test_stream_fallback_does_not_start_another_summary_query(monkeypatch, fallback):
    from mato_loop_backend.api.routes import events as route

    broker = ChangeEventBroker()
    monkeypatch.setattr(route, "change_events", broker)
    user_id, initial_id, later_id = uuid4(), uuid4(), uuid4()
    started = asyncio.Event()

    async def stalled_projection(*_args):
        started.set()
        await asyncio.Future()

    load = AsyncMock(side_effect=stalled_projection)
    monkeypatch.setattr(route, "change_summaries", load)
    async with aclosing((await sse_response(route, user_id)).body_iterator) as stream, asyncio.timeout(1):
        await anext(stream)
        broker.publish(user_id, {("messages", initial_id)})
        first = asyncio.create_task(anext(stream))
        await started.wait()
        if fallback == "reset":
            broker.publish(user_id, {("all", None)})
            assert sse_hints(await first) == [{"resource": "all", "sessionId": None, "backgroundCompactions": {}}]
        else:
            queued = {("messages", uuid4()) for _ in range(MAX_BATCH_CHANGES)}
            broker.publish(user_id, queued)
            broker.publish(user_id, {("messages", later_id)})
            first_frame, last_frame = await first, await anext(stream)
            assert not first_frame.startswith("id:") and last_frame.startswith("id:")
            first_hints, last_hints = sse_hints(first_frame), sse_hints(last_frame)
            assert max(len(first_hints), len(last_hints)) <= MAX_BATCH_CHANGES
            assert {(hint["resource"], UUID(hint["sessionId"])) for hint in first_hints + last_hints} == (
                queued | {("messages", initial_id), ("messages", later_id)}
            )

        broker.publish(user_id, {("messages", later_id)})
        later = await anext(stream)
        assert later.startswith("id:") and sse_hints(later) == [{"resource": "messages", "sessionId": str(later_id)}]
        load.assert_awaited_once()


def test_only_confirmed_inserts_preserve_the_cached_preview():
    from mato_loop_backend.api.routes import events as route

    target = uuid4()
    inserted = ("message_insert", target)
    active = {str(target): {"id": str(target), "archived": False, "readOnly": False}}

    def hint(batch, summaries):
        hints = route._summary_hints(ChangeBatch(batch), (summaries, {}))
        row, = sse_hints(route._event("changed", hints))
        return row["resource"], row.get("insertOnly")

    assert hint({inserted}, active) == ("messages", True)
    assert hint({inserted, ("messages", target)}, active) == ("messages", None)
    assert hint({inserted}, {}) == ("messages", None)
    assert hint({inserted}, {str(target): None}) == ("messages", None)


@pytest.mark.parametrize("role", ["user", "assistant", "tool"])
async def test_native_session_and_bulk_message_changes(request, monkeypatch, role):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    from mato_loop_backend.api.routes import events as route
    from mato_loop_backend.models import (
        AgentRun,
        ChatSession,
        Message,
        Project,
        UserAccount,
        VoiceDelegation,
    )

    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, sync_session_class=changes.ChangeTrackingSession)
    monkeypatch.setattr(route, "AsyncSessionFactory", session_factory)
    broker = ChangeEventBroker()
    publish = Mock(wraps=broker.publish)
    monkeypatch.setattr(broker, "publish", publish)
    monkeypatch.setattr(changes, "change_events", broker)
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4()
    try:
        async with aclosing(broker.subscribe(user_id)) as stream, session_factory() as db:
            await anext(stream)
            db.add(UserAccount(id=user_id, username=f"events-{user_id}", password_hash="test"))
            await db.flush()
            db.add(Project(id=project_id, user_id=user_id, name="Event test"))
            await db.flush()
            publish.reset_mock()
            await db.commit()
            await anext(stream)
            db.add(ChatSession(
                id=session_id, user_id=user_id, project_id=project_id,
                last_read_at=datetime(2025, 1, 1, tzinfo=UTC),
            ))
            await db.flush()
            message = Message(session_id=session_id, role=role, content="Test")
            db.add(message)
            run = AgentRun(session_id=session_id, status="running")
            if role == "assistant":
                db.add(run)
            await db.commit()
            created = (await anext(stream)).changes
            if role == "assistant":
                async def overview(batch):
                    sessions, projects = await route.change_summaries(user_id, ChangeBatch(batch))
                    session, project = sessions[str(session_id)], projects[str(project_id)]
                    return session["activeRunStatus"], session["hasUnreadMessages"], project["hasUnreadMessages"]

                assert await overview(created) == ("running", True, True)
                assert await route.change_summaries(uuid4(), ChangeBatch(created)) == (
                    {str(session_id): None}, {str(project_id): None},
                )
                db.add(VoiceDelegation(
                    user_id=user_id, source_session_id=session_id, run_id=run.id,
                ))
                await db.commit()
                assert (await anext(stream)).changes == {("voice_tasks", session_id)}
                run.status = "completed"
                await db.commit()
                completed = (await anext(stream)).changes
                assert ("voice_tasks", session_id) in completed
                assert await overview(completed | {("project_summaries", project_id)}) == (None, True, True)
                await db.execute(update(ChatSession).where(ChatSession.id == session_id).values(
                    last_read_at=message.created_at,
                ).execution_options(matoloop_session_read=True))
                await db.commit()
                assert await overview((await anext(stream)).changes) == (None, False, False)
            publish.reset_mock()
            await db.execute(delete(Message).where(Message.session_id == session_id))
            await db.commit()
            assert (created, publish.call_args_list) == (
                {("sessions", session_id), ("project_summaries", project_id)}
                | ({("message_insert", session_id)} if role != "tool" else set()),
                [call(user_id, {("messages", session_id), ("project_summaries", project_id)})] if role != "tool" else [],
            )
    finally:
        async with session_factory() as db:
            await db.execute(delete(UserAccount).where(UserAccount.id == user_id))
            await db.commit()
        await engine.dispose()


@pytest.mark.parametrize("code", ["auth.sessionExpired", "auth.accountDisabled"])
async def test_stream_rechecks_auth_before_sending_more_changes(monkeypatch, code):
    from mato_loop_backend.api.routes import events as route

    user_id, secret_session_id = uuid4(), uuid4()
    clock = 0

    @asynccontextmanager
    async def session_factory():
        db = AsyncMock()
        db.scalar.return_value = None if code == "auth.sessionExpired" else SimpleNamespace(user_id=user_id)
        db.get.return_value = SimpleNamespace(is_active=False)
        yield db

    async def stream(_owner_id, _cursor, *, is_admin):
        nonlocal clock
        yield ChangeDelivery(ChangeBatch({("all", None)}), "initial")
        clock = 16
        yield ChangeDelivery(ChangeBatch({("sessions", secret_session_id)}), "private")

    monkeypatch.setattr(route, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(route, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(route.change_events, "subscribe", stream)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: SimpleNamespace(id=user_id, is_admin=False)
    app.dependency_overrides[get_db_session] = lambda: AsyncMock()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test",
        cookies={get_runtime_config().session_cookie_name: "test-token"},
    ) as client:
        response = await client.get("/events")
    assert '"resource": "all"' in response.text and str(secret_session_id) not in response.text

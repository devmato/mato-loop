import asyncio
import json
import runpy
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import Request
from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from mato_loop_backend import notifications
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes.notifications import (
    NotificationPresenceRequest,
    _decode_cursor,
    _encode_cursor,
    _notification_payload,
    delete_notification,
    list_notifications,
    mark_all_notifications_read,
    mark_notification_presence,
    mark_notification_read,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.models import (
    ApprovalRequest,
    ChatSession,
    Message,
    Notification,
    QuestionRequest,
    UserAccount,
)
from mato_loop_backend.notifications import (
    NotificationDraft,
    NotificationError,
    NotificationService,
)
from mato_loop_backend.web_push import WebPushMemoryApprovalTarget, web_push_payload


def _user() -> UserAccount:
    return UserAccount(id=uuid4(), username="test", password_hash="hash")


def _notification(user_id, *, created_at: datetime | None = None) -> Notification:
    return Notification(
        id=uuid4(),
        user_id=user_id,
        kind="automation.completed",
        title="Automation abgeschlossen",
        body="Der Lauf wurde abgeschlossen.",
        deduplication_key=f"automation-run:{uuid4()}:completed",
        created_at=created_at or datetime(2026, 8, 14, 8, 0, tzinfo=UTC),
    )


async def test_mark_notification_presence_is_user_scoped(monkeypatch) -> None:
    from mato_loop_backend.api.routes import notifications as notifications_route

    user = _user()
    mark = MagicMock()
    monkeypatch.setattr(notifications_route, "mark_user_present", mark)

    response = await mark_notification_presence(user, AsyncMock(spec=AsyncSession))

    assert response.status_code == 204
    mark.assert_called_once_with(user.id)


async def test_desktop_only_push_is_live_owner_scoped_and_rechecks_login(monkeypatch, tmp_path) -> None:
    from mato_loop_backend import push_content
    from mato_loop_backend.api.routes import events

    user = _user()
    item = _notification(user.id)
    item.session_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalars.return_value = [item]
    cipher = push_content.CredentialCipher(tmp_path / "test.key")
    monkeypatch.setattr(push_content, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(events, "require_login_session", AsyncMock(return_value=MagicMock(id=uuid4())))
    monkeypatch.setattr(notifications, "push_pause_remaining", lambda *_: 300)
    for module in (notifications, events):
        monkeypatch.setattr(module, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(events, "require_user", AsyncMock(side_effect=[user, ApiError(401, "auth.sessionExpired")]))
    request = Request({"type": "http", "headers": [], "query_string": f"desktopOwner={user.id}".encode()})
    response = await events.stream_changes(request, user, db)
    async with asyncio.timeout(2), aclosing(response.body_iterator) as stream, notifications.desktop_pushes(uuid4()) as other:
        await anext(stream)  # Initial reconciliation
        await NotificationService._dispatch_push(item, silent=True)
        assert all(queue.empty() for queue in notifications._desktop_clients[user.id])
        await NotificationService._dispatch_push(item)
        frame = await anext(stream)
        assert other.empty()
        assert frame.startswith("event: desktop-push\ndata: ")
        payload = json.loads(frame.split("data: ")[1])["notification"]
        assert (payload["notificationId"], payload["target"]["sessionId"], payload["silent"]) == (
            str(item.id), str(item.session_id), False,
        )
        await NotificationService._dispatch_push(item)
        assert await anext(stream, None) is None
    assert user.id not in notifications._desktop_clients


@pytest.mark.parametrize("kind", ["session.response", "agent.notice"])
async def test_response_and_agent_notice_do_not_wait_for_a_batch(monkeypatch, kind) -> None:
    user = _user()
    item = _notification(user.id)
    item.kind = kind
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[item]))
    deliver = AsyncMock()
    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(notifications.NativePushService, "prepare_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=object()))
    monkeypatch.setattr(notifications.WebPushService, "send", deliver)
    await NotificationService._dispatch_push(item)
    await asyncio.wait_for(notifications._push_batches[user.id, None].task, timeout=1)
    deliver.assert_awaited_once()


@pytest.mark.parametrize("ios", [False, True])
async def test_activity_during_push_preparation_only_bridges_mobile_transition(monkeypatch, ios) -> None:
    user = _user()
    notice = _notification(user.id)
    notice.kind, notice.session_id = "session.response", uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[notice]))
    batch = notifications._PushBatch(notices={notice.id: False}, ios_session=notice.session_id if ios else None)
    client_id = uuid4()
    send = AsyncMock()
    client = "ios" if ios else None

    async def prepare(_user_id):
        if db.scalars.await_count == 0:
            await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=client_id), client=client)
        return object()

    async def leave(batch, delay):
        send.assert_not_awaited()
        await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=client_id, active=False), client=client)

    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(notifications, "_wait_for_push", leave)
    monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr(notifications.NativePushService, "prepare_delivery", prepare)
    monkeypatch.setattr(notifications.NativePushService, "send", send)
    await asyncio.wait_for(notifications._deliver_push_batch(user.id, batch), timeout=2)
    await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=client_id, active=False))
    assert send.await_count == int(ios)


@pytest.mark.parametrize("ios_origin,chat_loaded", [(True, True), (True, False), (False, True)])
async def test_phone_background_during_reply_with_an_active_desktop(monkeypatch, ios_origin, chat_loaded):
    user, phone, desktop = _user(), uuid4(), uuid4()
    item = _notification(user.id)
    item.kind, item.session_id = "session.response", uuid4()
    prompt = Message(session_id=item.session_id, provider_data={"_matoloop": {"iosOrigin": True}})
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalar.side_effect = [*([item.session_id] if chat_loaded else []), prompt if ios_origin else None, item]
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[item]))
    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr(notifications.NativePushService, "prepare_delivery", AsyncMock(return_value=object()))
    monkeypatch.setattr(notifications.NativePushService, "send", send := AsyncMock())
    await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=desktop, pushSeconds=300))
    report = NotificationPresenceRequest(clientId=phone, sessionId=item.session_id if chat_loaded else None)
    await mark_notification_presence(user, db, report, client="ios")
    await NotificationService.deliver_message_after_commit(uuid4())
    await asyncio.sleep(0)
    send.assert_not_awaited()
    await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=phone, active=False), client="ios")
    if ios_origin:
        await asyncio.wait_for(notifications._push_batches[user.id, item.session_id].task, timeout=1)
        assert send.await_args.kwargs["ios_session"] == item.session_id
    await mark_notification_presence(user, db, NotificationPresenceRequest(clientId=desktop, active=False))
    assert send.await_count == int(ios_origin) and (user.id, None) not in notifications._push_batches


@pytest.mark.parametrize("still_pending", [True, False])
async def test_pause_reminds_once_for_unresolved_requests(monkeypatch, still_pending) -> None:
    user, session_id = _user(), uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    request_id = uuid4()
    second_session, second_request = uuid4(), uuid4()
    db.execute.return_value = [
        (request_id, session_id, "question"), (second_request, second_session, "agent_action"),
    ] if still_pending else []
    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    web, native = AsyncMock(), AsyncMock()
    for service, send in ((notifications.WebPushService, web), (notifications.NativePushService, native)):
        monkeypatch.setattr(service, "prepare_delivery", AsyncMock(return_value=object()))
        monkeypatch.setattr(service, "send", send)
    remaining = 120

    async def wait(batch, delay):
        nonlocal remaining
        assert delay == 120
        remaining = 0

    monkeypatch.setattr(notifications, "push_pause_remaining", lambda *_: remaining)
    monkeypatch.setattr(notifications, "_wait_for_push", wait)
    await NotificationService.deliver_request_after_commit(user.id, request_id, None)
    await NotificationService.deliver_request_after_commit(user.id, second_request, None)
    decision = _notification(user.id)
    decision.kind, decision.approval_id = "memory.approval", uuid4()
    await NotificationService._dispatch_push(decision)
    await notifications._push_batches[user.id, None].task
    assert web.await_count == 2 * int(still_pending)
    assert native.await_count == 2 * int(still_pending)
    if still_pending:
        assert {call.args[1].notification.target for call in web.await_args_list} == {
            notifications.WebPushSessionTarget(type="session", sessionId=session_id, questionId=request_id),
            notifications.WebPushSessionTarget(type="session", sessionId=second_session, approvalId=second_request),
        }
        assert {call.args[1].session_id: call.kwargs["requests"] for call in native.await_args_list} == {
            session_id: {request_id}, second_session: {second_request},
        }


@pytest.mark.parametrize("web_attempted", [True, False])
async def test_reminder_only_retries_if_focus_prevented_all_sends(monkeypatch, web_attempted) -> None:
    owner, request_id = uuid4(), uuid4()
    batch = notifications._PushBatch(requests={request_id})
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.execute.return_value = [(request_id, uuid4(), "question")]
    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    for service in (notifications.WebPushService, notifications.NativePushService):
        monkeypatch.setattr(service, "prepare_delivery", AsyncMock(return_value=object()))
    monkeypatch.setattr(notifications.WebPushService, "send", AsyncMock(return_value=web_attempted))
    monkeypatch.setattr(notifications.NativePushService, "send", AsyncMock(return_value=notifications.NativePushResult(deferred=True)))
    await notifications._remind_pending_requests(owner, batch)
    assert batch.requests == (set() if web_attempted else {request_id})


@pytest.mark.parametrize("state", ["unread", "read", "trashed"])
async def test_deferred_push_checks_current_notice_state(request, monkeypatch, state) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            session_factory = async_sessionmaker(connection, expire_on_commit=False)
            async with session_factory() as db:
                user = _user()
                user.username = f"trash-push-{user.id}"
                db.add(user)
                await db.flush()
                session = ChatSession(user_id=user.id)
                db.add(session)
                await db.flush()
                notice = _notification(user.id)
                notice.kind, notice.session_id = "session.response", session.id
                db.add(notice)
                if state == "read":
                    notice.read_at = datetime.now(UTC)
                elif state == "trashed":
                    session.delete_at = datetime.now(UTC) + timedelta(days=1)
                await db.flush()
            deliver = AsyncMock()
            monkeypatch.setattr(notifications, "AsyncSessionFactory", session_factory)
            monkeypatch.setattr(notifications.NativePushService, "prepare_delivery", AsyncMock(return_value=None))
            monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=object()))
            monkeypatch.setattr(notifications.WebPushService, "send", deliver)
            await notifications._deliver_push_batch(user.id, notifications._PushBatch(notices={notice.id: False}))
            assert deliver.await_count == (1 if state == "unread" else 0)
    finally:
        await engine.dispose()


def test_notification_model_deletes_notices_when_session_is_deleted() -> None:
    foreign_keys = {column.name: next(iter(column.foreign_keys)) for column in Notification.__table__.columns if column.foreign_keys}

    assert foreign_keys["user_id"].ondelete == "CASCADE"
    assert foreign_keys["session_id"].ondelete == "CASCADE"
    assert any(
        constraint.name == "uq_notifications_user_deduplication_key"
        for constraint in Notification.__table__.constraints
    )


async def test_session_deletion_and_migration_remove_only_session_notices(request) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            async with AsyncSession(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                user = _user()
                user.username = f"deleted-notice-{user.id}"
                db.add(user)
                await db.flush()
                session = ChatSession(user_id=user.id)
                db.add(session)
                await db.flush()
                linked, orphan, independent = [_notification(user.id) for _ in range(3)]
                linked.session_id = session.id
                linked.kind = orphan.kind = "agent.notice"
                independent.kind = "memory.approval"
                db.add_all([linked, orphan, independent])
                await db.flush()
                path = Path(__file__).parents[1] / "alembic/versions/d99f4a6c781b_cascade_session_notifications.py"
                upgrade = runpy.run_path(path)["upgrade"]

                def migrate(connection):
                    with Operations.context(MigrationContext.configure(connection)):
                        upgrade()

                await connection.run_sync(migrate)
                await db.delete(session)
                await db.flush()
                assert list(await db.scalars(select(Notification.id).where(
                    Notification.user_id == user.id,
                ))) == [independent.id]
    finally:
        await engine.dispose()


def test_notification_draft_normalizes_text_and_rejects_blanks() -> None:
    draft = NotificationDraft(
        user_id=uuid4(),
        kind="automation.completed",
        title="  Fertig  ",
        body="  Ergebnis  ",
        deduplication_key="  run:1  ",
    )

    assert (draft.title, draft.body, draft.deduplication_key) == (
        "Fertig",
        "  Ergebnis",
        "run:1",
    )
    with pytest.raises(ValidationError):
        NotificationDraft(
            user_id=uuid4(),
            kind="automation.completed",
            title="   ",
            deduplication_key="run:2",
        )


async def test_notification_creation_is_idempotent_and_does_not_commit() -> None:
    created_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.sync_session = Session()
    db.scalar.return_value = created_id
    draft = NotificationDraft(
        user_id=uuid4(),
        kind="automation.completed",
        title="Fertig",
        deduplication_key="automation-run:1:completed",
    )

    result = await NotificationService.create(db, draft)

    assert result == created_id
    statement = db.scalar.await_args.args[0]
    sql = str(statement)
    assert "INSERT INTO notifications" in sql
    assert "ON CONFLICT ON CONSTRAINT uq_notifications_user_deduplication_key DO NOTHING" in sql
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("target", ["session_id", "approval_id"])
async def test_notification_creation_rejects_foreign_target(target) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    draft = NotificationDraft(
        user_id=uuid4(),
        **{target: uuid4()},
        kind="automation.completed",
        title="Fertig",
        deduplication_key="automation-run:1:completed",
    )

    with pytest.raises(NotificationError, match="notification.targetNotFound"):
        await NotificationService.create(db, draft)

    db.commit.assert_not_awaited()


@pytest.mark.parametrize("request_type", ["agent_action", "memory_change"])
async def test_approval_notice_preserves_snapshot_and_links_to_its_decision_context(monkeypatch, request_type) -> None:
    approval = ApprovalRequest(
        id=uuid4(), user_id=uuid4(), session_id=uuid4(), request_type=request_type,
        title="Freigabe erforderlich", summary="Vorschlag prüfen", created_at=datetime.now(UTC),
    )
    create = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(NotificationService, "create", create)
    db = AsyncMock(spec=AsyncSession)
    await NotificationService.create_for_approval(db, approval)
    draft = create.await_args.args[1]
    item = Notification(id=uuid4(), **draft.model_dump(), created_at=approval.created_at)
    payload = _notification_payload(item).model_dump(mode="json", by_alias=True)
    if request_type == "memory_change":
        assert WebPushMemoryApprovalTarget.model_validate_json(
            json.dumps(payload["target"])
        ).model_dump(mode="json", by_alias=True) == payload["target"]
    assert (payload["title"], payload["body"], payload["target"]) == (
        approval.title, approval.summary,
        {"type": "memoryApproval", "approvalId": str(approval.id), "sessionId": str(approval.session_id)} if request_type == "memory_change"
        else {"type": "session", "sessionId": str(approval.session_id), "approvalId": str(approval.id)},
    )


async def test_question_notice_uses_its_source_session(monkeypatch) -> None:
    owner_id = uuid4()
    request = QuestionRequest(id=uuid4(), session_id=uuid4(), questions=[{"question": "Welche Datei?"}])
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = owner_id
    create = AsyncMock()
    monkeypatch.setattr(NotificationService, "create", create)
    await NotificationService.create_for_question(db, request)
    draft = create.await_args.args[1]
    assert (draft.user_id, draft.session_id, draft.body, draft.deduplication_key) == (
        owner_id, request.session_id, "Welche Datei?", f"question:{request.id}",
    )
    item = Notification(id=uuid4(), **draft.model_dump(), created_at=datetime.now(UTC))
    assert _notification_payload(item).target == notifications.WebPushSessionTarget(
        type="session", sessionId=request.session_id, questionId=request.id,
    )


async def test_notification_page_is_owner_scoped_and_uses_full_keyset() -> None:
    user_id = uuid4()
    cursor_time = datetime(2026, 8, 14, 8, 0, tzinfo=UTC)
    cursor_id = uuid4()
    scalar_result = MagicMock()
    scalar_result.all.return_value = []
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = scalar_result

    await NotificationService.list_page(
        db, user_id, page_size=20, cursor=(cursor_time, cursor_id)
    )

    statement = db.scalars.await_args.args[0]
    sql = str(statement)
    assert "notifications.user_id =" in sql
    assert "notifications.created_at <" in sql
    assert "notifications.created_at =" in sql
    assert "notifications.id <" in sql
    assert "ORDER BY notifications.created_at DESC, notifications.id DESC" in sql
    assert 21 in statement.compile().params.values()


async def test_read_mutations_lock_the_user_before_notification_state() -> None:
    user = _user()
    item = _notification(user.id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [user.id, item]

    result = await NotificationService.mark_read(db, user.id, item.id)

    assert result is item
    assert item.read_at is not None
    first_statement, second_statement = [call.args[0] for call in db.scalar.await_args_list]
    assert "FROM user_accounts" in str(first_statement)
    assert "FOR UPDATE" in str(first_statement)
    assert "FROM notifications" in str(second_statement)
    assert "FOR UPDATE" in str(second_statement)


def test_notification_cursor_is_owner_bound() -> None:
    user_id = uuid4()
    created_at = datetime(2026, 8, 14, 8, 0, tzinfo=UTC)
    notification_id = uuid4()
    cursor = _encode_cursor(user_id, created_at, notification_id)

    assert _decode_cursor(cursor, user_id) == (created_at, notification_id)
    with pytest.raises(ApiError) as exc_info:
        _decode_cursor(cursor, uuid4())

    assert exc_info.value.code == "validation.invalid"
    assert exc_info.value.field == "cursor"


@pytest.mark.parametrize("source,expected", [
    (
        "# **Bericht**\n\n[Dokument](https://example.test/" + "x" * 600 + ")\n\n"
        "- `status_code`\n- ~~erledigt~~\n\n" + "weiter " * 90,
        "Bericht Dokument status_code erledigt" + " weiter" * 66 + "…",
    ),
    ('    print("**warning**")\n', 'print("**warning**")'),
])
async def test_notification_previews_remove_markdown_before_truncating(monkeypatch, source, expected) -> None:
    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Test", session_type="chat")
    db = AsyncMock(spec=AsyncSession)
    db.sync_session = Session()
    db.scalar.return_value = session
    create = AsyncMock()
    monkeypatch.setattr(NotificationService, "create", create)
    await NotificationService.create_for_message(db, Message(
        id=uuid4(), session_id=session.id, role="assistant", content=source, created_at=datetime.now(UTC),
    ))
    item = Notification(id=uuid4(), **create.await_args.args[1].model_dump(), created_at=datetime.now(UTC))
    previews = [
        _notification_payload(item).body,
        web_push_payload(title=item.title, body=item.body, tag="notice", target=None).notification.body,
    ]
    assert previews == [expected] * 2


async def test_notification_list_returns_cursor_target_and_global_unread_count(monkeypatch) -> None:
    monkeypatch.setattr("mato_loop_backend.api.routes.notifications.MemoryService.reconcile_approvals", AsyncMock(return_value=False))
    user = _user()
    first = _notification(user.id)
    first.session_id = uuid4()
    overflow = _notification(
        user.id, created_at=datetime(2026, 8, 13, 8, 0, tzinfo=UTC)
    )
    monkeypatch.setattr(
        NotificationService, "list_page", AsyncMock(return_value=[first, overflow])
    )
    monkeypatch.setattr(NotificationService, "unread_count", AsyncMock(return_value=7))

    dismissed = uuid4()
    monkeypatch.setattr(NotificationService, "unread_ids", AsyncMock(return_value={overflow.id}))
    result = await list_notifications(user, AsyncMock(spec=AsyncSession), page_size=1,
                                      preview_ids={first.id, overflow.id, dismissed})
    payload = result.model_dump(mode="json", by_alias=True)

    assert payload["inactivePreviews"] == [str(dismissed)]
    assert payload["unreadCount"] == 7
    assert payload["nextCursor"]
    assert payload["items"][0]["target"] == {
        "type": "session",
        "sessionId": str(first.session_id),
    }
    assert "deduplicationKey" not in payload["items"][0]


async def test_mark_read_is_owner_scoped_idempotent_and_committed(monkeypatch) -> None:
    user = _user()
    item = _notification(user.id)
    item.read_at = datetime(2026, 8, 14, 9, 0, tzinfo=UTC)
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(NotificationService, "mark_read", AsyncMock(return_value=item))
    monkeypatch.setattr(NotificationService, "unread_count", AsyncMock(return_value=2))

    result = await mark_notification_read(item.id, user, db)

    assert result.unread_count == 2
    NotificationService.mark_read.assert_awaited_once_with(db, user.id, item.id)
    db.commit.assert_awaited_once()


async def test_mark_all_read_commits_and_returns_authoritative_count(monkeypatch) -> None:
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(NotificationService, "mark_all_read", AsyncMock(return_value=4))
    monkeypatch.setattr(NotificationService, "unread_count", AsyncMock(return_value=1))

    result = await mark_all_notifications_read(user, db)

    assert result.updated_count == 4
    assert result.unread_count == 1
    db.commit.assert_awaited_once()


@pytest.mark.parametrize("mode,kind", [
    (mode, kind)
    for mode in ["session", "individual", "all"]
    for kind in ["session.response", "approval.requested", "question.requested"]
] + [("migration", "session.response")])
async def test_session_notices_are_deleted_on_read_without_losing_other_notices(request, mode, kind) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            async with AsyncSession(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                user, other = _user(), _user()
                user.username, other.username = f"notice-{user.id}", f"notice-{other.id}"
                db.add_all([user, other])
                await db.flush()
                session = ChatSession(user_id=user.id, title="Read boundary")
                db.add(session)
                await db.flush()
                through = datetime.now(UTC) - timedelta(seconds=2)
                items = [_notification(owner.id, created_at=through + timedelta(seconds=offset))
                         for owner, offset in [(user, 0), (user, 1), (user, 0), (other, 0), (user, -1), (user, 0.5)]]
                for item in [items[0], items[1], items[3], items[4]]:
                    item.kind = kind
                items[2].kind = "memory.approval"
                items[5].kind = "agent.notice"
                for item in [*items[:3], *items[4:]]:
                    item.session_id = session.id
                if mode == "migration":
                    for item in [items[0], items[2], items[4]]:
                        item.read_at = through
                db.add_all(items)
                await db.flush()
                ids = [item.id for item in items]
                if mode == "session":
                    await NotificationService.mark_session_read(
                        db, user.id, session.id, through if kind == "session.response" else None,
                    )
                elif mode == "individual":
                    await mark_notification_read(items[0].id, user, db)
                    result = await mark_notification_read(items[0].id, user, db)
                    assert result.notification is None
                    await mark_notification_read(items[3].id, user, db)
                elif mode == "all":
                    await mark_all_notifications_read(user, db)
                else:
                    path = Path(__file__).parents[1] / "alembic/versions/b92e7594d532_remove_read_response_notifications.py"
                    upgrade = runpy.run_path(path)["upgrade"]

                    def cleanup(connection):
                        with Operations.context(MigrationContext.configure(connection)):
                            upgrade()

                    await connection.run_sync(cleanup)
                remaining = (await db.execute(select(Notification.id, Notification.read_at).where(
                    Notification.id.in_(ids),
                ))).all()
                assert {(item.id, item.read_at is not None) for item in remaining} == {
                    (ids[2], mode != "individual"), (ids[3], False),
                    (ids[5], mode in {"session", "all"}),
                    *([(ids[1], False)] if mode in {"individual", "migration"}
                      or (mode == "session" and kind == "session.response") else []),
                    *([(ids[4], False)] if mode == "individual" else []),
                }
    finally:
        await engine.dispose()


async def test_parallel_request_notices_release_connections_before_push(request, monkeypatch) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    user = _user()
    user.username = f"parallel-notice-{user.id}"
    user_id = user.id
    monkeypatch.setattr("mato_loop_backend.notifications.AsyncSessionFactory", sessions)

    async def deliver(*_args):
        assert engine.pool.checkedout() == 0

    push = AsyncMock(side_effect=deliver)
    monkeypatch.setattr(notifications.NativePushService, "prepare_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=object()))
    monkeypatch.setattr(notifications.WebPushService, "send", push)
    try:
        async with sessions() as db:
            db.add(user)
            await db.flush()
            session = ChatSession(user_id=user_id, title="Concurrent requests")
            db.add(session)
            await db.commit()
            session_id = session.id
        flushed = asyncio.Barrier(2)

        async def create_request():
            async with sessions() as db:
                approval = ApprovalRequest(
                    user_id=user_id, session_id=session_id, request_type="agent_action",
                    action_kind="read", title="Lesen erlauben?", summary="Datei lesen",
                    capability="filesystem.read", resource_type="path", resource_scope="/notes",
                )
                db.add(approval)
                await db.flush()
                await flushed.wait()
                notification_id = await NotificationService.create_for_approval(db, approval)
                await db.commit()
                return notification_id

        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            pending = [tasks.create_task(create_request()) for _ in range(2)]
        for task in pending:
            await NotificationService.deliver_after_commit(task.result())
        assert push.await_count == 2
    finally:
        async with sessions() as db:
            await db.execute(delete(UserAccount).where(UserAccount.id == user_id))
            await db.commit()
        await engine.dispose()


async def test_voice_missed_pages_survive_focus_without_replaying_visible_results(request, monkeypatch):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    from mato_loop_backend.settings import TrustLevel
    from mato_loop_backend.voice import navigation
    from mato_loop_backend.voice.service import LiveConnection

    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            user = _user()
            user.username = f"missed-{user.id}"
            db.add(user)
            await db.flush()
            now = datetime.now(UTC)
            chat = ChatSession(user_id=user.id, title="Build", last_read_at=now - timedelta(hours=1))
            db.add(chat)
            await db.flush()
            live = LiveConnection(uuid4(), uuid4(), user.id, uuid4(), None, '', '', False, TrustLevel.PUBLIC)
            navigation.focus(live, True)
            messages = [Message(session_id=chat.id, role='assistant', content=f'Build {i}', created_at=now) for i in range(12)]
            db.add_all(messages)
            await db.flush()
            monkeypatch.setattr(notifications, 'session_is_present', MagicMock(side_effect=[False] + [True] * 11))
            monkeypatch.setattr(notifications, 'record_change', lambda db, owner, kind, key=None: navigation.result_events(live, [(kind, key)]))
            for message in messages:
                await NotificationService.create_for_message(db, message)
            first = await navigation.notices(db, live, requested=True)
            navigation.focus(live, False)
            live.notices_pending = True
            assert not await navigation.notices(db, live)
            second = await navigation.notices(db, live, requested=True)
            assert [ref.message_id for ref in first.sources + second.sources] == sorted((m.id for m in messages), reverse=True)
    finally:
        await engine.dispose()


@pytest.mark.parametrize("already_read", [False, True])
async def test_response_notification_is_skipped_when_seen(monkeypatch, already_read) -> None:
    now = datetime.now(UTC)
    session = ChatSession(
        id=uuid4(), user_id=uuid4(), title="Test", session_type="chat",
        last_read_at=now if already_read else None,
    )
    db = AsyncMock(spec=AsyncSession)
    db.sync_session = Session()
    db.scalar.return_value = session
    monkeypatch.setattr("mato_loop_backend.notifications.session_is_present", lambda *_, **kw: not already_read)
    create = AsyncMock()
    monkeypatch.setattr(NotificationService, "create", create)
    await NotificationService.create_for_message(db, Message(
        id=uuid4(), session_id=session.id, role="assistant", content="Done", created_at=now,
    ))
    create.assert_not_awaited()


@pytest.mark.parametrize("kind", ["approval.requested", "question.requested", "memory.approval", "agent.notice"])
async def test_session_request_notices_are_skipped_while_present(monkeypatch, kind) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.sync_session = Session()
    db.scalar.return_value = uuid4()
    monkeypatch.setattr("mato_loop_backend.notifications.session_is_present", lambda *_: True)
    result = await NotificationService.create(db, NotificationDraft(
        user_id=uuid4(), session_id=uuid4(), kind=kind,
        title="Bitte prüfen", deduplication_key="request:1",
    ))
    assert (result is None) == (kind in {"approval.requested", "question.requested"})


async def test_presence_rejects_another_owners_session() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    with pytest.raises(ApiError, match="session.notFound"):
        await mark_notification_presence(_user(), db, NotificationPresenceRequest(
            clientId=uuid4(), sessionId=uuid4(),
        ))


async def test_delete_notification_is_owner_scoped_and_committed() -> None:
    user, notification_id = _user(), uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [notification_id, 2]
    result = await delete_notification(notification_id, user, db)
    statement = db.scalar.await_args_list[0].args[0]
    assert user.id in statement.compile().params.values()
    assert result == {"unreadCount": 2}
    db.commit.assert_awaited_once()


@pytest.mark.parametrize("created", [True, False])
async def test_agent_notification_uses_current_owner_and_session(monkeypatch, created) -> None:
    from types import SimpleNamespace

    from mato_loop_backend.tools.arguments import NotifyArguments
    from mato_loop_backend.tools.interaction import _notify

    session = ChatSession(id=uuid4(), user_id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    notification_id, run_id = uuid4(), uuid4()
    create, deliver = AsyncMock(return_value=(notification_id, created)), AsyncMock()
    monkeypatch.setattr(NotificationService, "upsert_agent_notice", create)
    monkeypatch.setattr(NotificationService, "deliver_after_commit", deliver)
    result = await _notify(NotifyArguments(title="Preis gefallen", body="Unter 10 Euro."), SimpleNamespace(
        db=db, session=session, run_id=run_id, tool_call=SimpleNamespace(id="call-1"),
    ))
    draft = create.await_args.args[1]
    assert (draft.user_id, draft.session_id, draft.kind) == (session.user_id, session.id, "agent.notice")
    assert draft.deduplication_key == f"tool:{run_id}"
    assert json.loads(result.content) == {"notificationId": str(notification_id), "created": created, "updated": not created}
    db.commit.assert_awaited_once()
    deliver.assert_awaited_once_with(notification_id, silent=not created)


@pytest.mark.parametrize("mode,outcome", [
    (None, "notify"), (None, "silence"), (None, "normal"), (None, "other_run"),
    (None, "tool_error"), (None, "runtime_error"), (None, "earlier_unread"),
    ("always", "silence"), ("always", "notify"), ("errors_only", "notify"),
    ("errors_only", "normal"), ("errors_only", "runtime_error"),
])
async def test_response_notification_uses_persisted_current_run_tool_outcome(request, monkeypatch, mode, outcome) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    from types import SimpleNamespace

    from mato_loop_backend.agent.tool_round import persist_tool_result
    from mato_loop_backend.media.attachments import AttachmentService
    from mato_loop_backend.models import AgentRun, Project
    from mato_loop_backend.project_status import unread_project_sessions
    from mato_loop_backend.providers.base import ToolCall
    from mato_loop_backend.sessions.service import list_sessions
    from mato_loop_backend.settings import InstanceLimits, TrustLevel
    from mato_loop_backend.tools.arguments import NotifyArguments, ToolArguments
    from mato_loop_backend.tools.contracts import ToolResult
    from mato_loop_backend.tools.interaction import _notify, _silence

    monkeypatch.setattr(NotificationService, "deliver_after_commit", AsyncMock())
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            async with AsyncSession(connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
                user = _user()
                user.username = f"quiet-{user.id}"
                db.add(user)
                await db.flush()
                project = Project(user_id=user.id, name="Check")
                db.add(project)
                await db.flush()
                now = datetime.now(UTC)
                session = ChatSession(
                    user_id=user.id, project_id=project.id, title="Check",
                    created_at=now - timedelta(days=2), last_read_at=now - timedelta(seconds=1),
                )
                db.add(session)
                quiet = (mode == "errors_only" and outcome != "runtime_error") or (not mode and outcome == "silence")
                if quiet:
                    recent = ChatSession(
                        user_id=user.id, project_id=project.id, title="Recent", created_at=now - timedelta(days=1),
                    )
                    db.add(recent)
                await db.flush()
                if outcome == "earlier_unread":
                    db.add(Message(session_id=session.id, role="assistant", content="Earlier unread answer"))
                prompt = Message(session_id=session.id, role="user", content="Check", created_at=now)
                if mode:
                    prompt.provider_data = {"_matoloop": {"source": {"type": "automationRun", "notificationMode": mode}}}
                db.add(prompt)
                await db.flush()
                run = AgentRun(
                    id=uuid4(), session_id=session.id, input_message_id=prompt.id, automation_origin=True,
                    status="failed" if outcome == "runtime_error" else "completed", completed_at=now,
                )
                db.add(run)
                await db.flush()
                call = ToolCall("notice", "notify" if outcome == "notify" else "silence", {})
                context = SimpleNamespace(db=db, session=session, run_id=run.id, tool_call=call)
                result = await _notify(NotifyArguments(title="Done", body="Finished"), context) if outcome == "notify" else await _silence(ToolArguments(), context)
                if outcome == "notify" and mode != "errors_only":
                    for priority in ("warning", "urgent"):
                        context.tool_call = ToolCall(f"correct-{priority}", "notify", {})
                        await _notify(NotifyArguments(title="Corrected", body="Complete", priority=priority), context)
                    notices = list(await db.scalars(select(Notification).where(Notification.user_id == user.id)))
                    assert [(_notification_payload(item).title, item.body, item.priority, str(item.id)) for item in notices] == [
                        ("🚨 Corrected", "Complete", "urgent", json.loads(result.content)["notificationId"]),
                    ]
                    # Removing a notice must not restore the duplicate completion notification.
                    await db.execute(delete(Notification).where(Notification.user_id == user.id))
                    await _notify(NotifyArguments(title="Another correction", body="Still complete"), context)
                    assert list(await db.scalars(select(Notification.id).where(Notification.user_id == user.id))) == []
                if outcome == "tool_error":
                    result = ToolResult.error("tool.unavailable")
                if outcome != "normal":
                    await persist_tool_result(
                        db, SimpleNamespace(id=uuid4()) if outcome == "other_run" else run, session, call,
                        content=result.content, metadata=result.metadata, attachments=(), file_actions=(),
                        trust_level=TrustLevel.PUBLIC,
                        limits=InstanceLimits(), attachment_service=AttachmentService,
                    )
                message = Message(
                    session_id=session.id, role="assistant", content="Still running",
                    error_code="agent.failed" if outcome == "runtime_error" else None,
                    error_run_id=run.id if outcome == "runtime_error" else None,
                    provider_data={"_matoloop": {"runId": str(run.id)}},
                )
                db.add(message)
                await db.flush()
                run.result_message_id = message.id
                await NotificationService.create_for_message(db, message)
                kinds = list((await db.scalars(select(Notification.kind).where(Notification.user_id == user.id))).all())
                assert kinds == ([] if quiet or outcome in {"notify", "earlier_unread"} else ["session.response"])

                async def serialize(_db, item, **kwargs):
                    return {"id": str(item.id), "unread": kwargs["has_unread_messages"]}

                async def serializer_factory(_db, _sessions):
                    return serialize

                summaries = await list_sessions(
                    db, user.id, page_size=10, cursor=None, project_id=project.id,
                    standalone=False, session_serializer_factory=serializer_factory, sort="recent", home_session_ids=[],
                )
                project_unread = await db.scalar(
                    select(unread_project_sessions()).select_from(Project).where(Project.id == project.id)
                )
                if quiet:
                    assert [item["id"] for item in summaries["items"]] == [str(recent.id), str(session.id)]
                assert (summaries["items"][-1]["unread"], project_unread) == (not quiet,) * 2
    finally:
        await engine.dispose()

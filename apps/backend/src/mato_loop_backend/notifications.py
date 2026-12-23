from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import String, and_, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from mato_loop_backend.apns import NativePushResult, NativePushService
from mato_loop_backend.db.changes import record_change
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.message_content import canonical_assistant_content
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    Automation,
    AutomationRun,
    ChatSession,
    Message,
    Notification,
    QuestionRequest,
    UserAccount,
)
from mato_loop_backend.notification_content import NotificationPriority, notification_title
from mato_loop_backend.sessions.presence import push_pause_remaining, session_is_present
from mato_loop_backend.sessions.state import archived_session_clause, deleted_session_clause
from mato_loop_backend.web_push import (
    WebPushMemoryApprovalTarget,
    WebPushNotificationCenterTarget,
    WebPushPayload,
    WebPushService,
    WebPushSessionTarget,
    WebPushTarget,
    web_push_payload,
)

SESSION_REQUEST_KINDS = ("approval.requested", "question.requested")
READ_ONCE_KINDS = ("session.response", *SESSION_REQUEST_KINDS)
IMMEDIATE_PUSH_KINDS = (*SESSION_REQUEST_KINDS, "memory.approval")
PUSH_BATCH_SECONDS = 30.0
logger = logging.getLogger(__name__)


@dataclass
class _PushBatch:
    ready_at: float = 0.0
    catch_up: bool = False
    notices: dict[UUID, bool] = field(default_factory=dict)
    requests: set[UUID] = field(default_factory=set)
    block_changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


_push_batches: dict[UUID, _PushBatch] = {}
_push_syncs: dict[UUID, asyncio.Task] = {}
_sync_needed: set[UUID] = set()
_desktop_clients: dict[UUID, set[asyncio.Queue[WebPushPayload]]] = {}


@asynccontextmanager
async def desktop_pushes(user_id: UUID) -> AsyncIterator[asyncio.Queue[WebPushPayload]]:
    # Live only: preview contents must not enter the change stream replay history.
    queue: asyncio.Queue[WebPushPayload] = asyncio.Queue(maxsize=32)
    clients = _desktop_clients.setdefault(user_id, set())
    clients.add(queue)
    try:
        yield queue
    finally:
        clients.remove(queue)
        if not clients:
            del _desktop_clients[user_id]


async def _send_desktop_push(user_id: UUID, payload: WebPushPayload) -> bool:
    # Silent corrections cannot replace a native toast without alerting again.
    if payload.notification.silent or push_pause_remaining(user_id):
        return False
    clients = _desktop_clients.get(user_id, ())
    for queue in clients:
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)
    return bool(clients)


def _batch_for(user_id: UUID) -> _PushBatch:
    batch = _push_batches.get(user_id)
    if batch is None:
        batch = _push_batches[user_id] = _PushBatch()
        batch.task = asyncio.create_task(_deliver_push_batch(user_id, batch))
    return batch


def _notification_push_target(item: Notification) -> WebPushTarget | None:
    if item.kind == "memory.approval" and item.approval_id is not None:
        return WebPushMemoryApprovalTarget(
            type="memoryApproval", approvalId=item.approval_id, sessionId=item.session_id,
        )
    if item.session_id:
        return WebPushSessionTarget(type="session", sessionId=item.session_id)
    return None


def _notification_push_payload(item: Notification, *, silent: bool = False) -> WebPushPayload:
    return web_push_payload(
        title=notification_title(item.title, item.priority), body=item.body, tag=f"notification:{item.id}",
        notification_id=item.id, silent=silent,
        target=_notification_push_target(item),
    )


async def _wait_for_push(batch: _PushBatch, delay: float) -> None:
    try:
        await asyncio.wait_for(batch.block_changed.wait(), timeout=delay)
    except TimeoutError:
        pass


async def _send_pushes(user_id: UUID, sends: Sequence[Awaitable[bool | NativePushResult]]) -> float | None:
    # A client can regain focus during per-device validation. Never replay a partial send.
    results = await asyncio.gather(*sends)
    if any(result.attempted if isinstance(result, NativePushResult) else result for result in results):
        return None
    return push_pause_remaining(user_id) or None


async def _send_pending_push(
    user_id: UUID, notices: dict[UUID, bool], *, batch: _PushBatch | None = None,
) -> float | None:
    """Return a deferral in seconds, or None if this set of notices is finished."""
    pending = notices.copy()
    web, native = await asyncio.gather(
        WebPushService.prepare_delivery(user_id), NativePushService.prepare_delivery(user_id),
    )
    has_delivery = web is not None or native is not None or user_id in _desktop_clients
    items = []
    if has_delivery:
        async with AsyncSessionFactory() as db:
            items = (await db.scalars(select(Notification).outerjoin(ChatSession).where(
                Notification.user_id == user_id, Notification.id.in_(pending),
                Notification.read_at.is_(None),
                or_(Notification.session_id.is_(None), ~deleted_session_clause()),
            ))).all()

    if batch is not None and (batch.block_changed.is_set() or pending != notices):
        return 0.0
    delay = push_pause_remaining(user_id) if has_delivery else 0.0
    if delay > 0:
        return delay

    # Retire the validated window at handoff, not after network I/O: new arrivals
    # during the send get their own window, including corrections to existing IDs.
    notices.clear()
    catch_up = batch is not None and batch.catch_up
    if batch is not None:
        batch.catch_up = False
    if items:
        silent = all(pending[item.id] for item in items)
        center_target = WebPushNotificationCenterTarget(type="actions")
        sends = []
        if web is not None or user_id in _desktop_clients:
            payload = _notification_push_payload(items[0], silent=silent) if len(items) == 1 else web_push_payload(
                title=f"{len(items)} neue Session-Hinweise",
                body="Öffne die Benachrichtigungen, um die ungelesenen Hinweise zu sehen.",
                tag="session-responses", target=center_target, silent=silent,
            )
            if web is not None:
                sends.append(WebPushService.send(web, payload))
            if user_id in _desktop_clients:
                sends.append(_send_desktop_push(user_id, payload))
        if native is not None:
            groups: dict[UUID | None, list[Notification]] = {}
            for item in items:
                groups.setdefault(item.session_id, []).append(item)
            native_groups = [items] if catch_up else groups.values()
            for group in native_groups:
                target = (center_target if catch_up and len(groups) > 1
                          else _notification_push_target(group[0]) or center_target)
                sends.append(NativePushService.send(native, target, silent=all(pending[item.id] for item in group),
                                                    notices={item.id for item in group}))
        delay = await _send_pushes(user_id, sends)
        if delay and batch is not None:
            for item in items:
                notices[item.id] = notices.get(item.id, True) and pending[item.id]
            batch.catch_up = True
        return delay
    return None


async def _remind_pending_requests(user_id: UUID, batch: _PushBatch) -> None:
    # Reading a chat can delete the notice without resolving the underlying request.
    pending = batch.requests.copy()
    web, native = await asyncio.gather(
        WebPushService.prepare_delivery(user_id), NativePushService.prepare_delivery(user_id),
    )
    if web is None and native is None and user_id not in _desktop_clients:
        batch.requests.difference_update(pending)
        return
    available = ~deleted_session_clause()
    approvals = select(ApprovalRequest.session_id, ApprovalRequest.id).outerjoin(ChatSession, ChatSession.id == ApprovalRequest.session_id).where(
        ApprovalRequest.id.in_(pending), ApprovalRequest.user_id == user_id, ApprovalRequest.status == "pending",
        or_(and_(ChatSession.user_id == user_id, available),
            and_(ApprovalRequest.session_id.is_(None), ApprovalRequest.request_type == "memory_change")),
    )
    questions = select(QuestionRequest.session_id, QuestionRequest.id).join(ChatSession, ChatSession.id == QuestionRequest.session_id).where(
        QuestionRequest.id.in_(pending), QuestionRequest.status == "pending", ChatSession.user_id == user_id, available,
    )
    async with AsyncSessionFactory() as db:
        groups: dict[UUID | None, set[UUID]] = {}
        for session_id, request_id in await db.execute(approvals.union_all(questions)):
            groups.setdefault(session_id, set()).add(request_id)
    if push_pause_remaining(user_id) or batch.block_changed.is_set() or pending != batch.requests:
        return
    batch.requests.clear()
    if not groups:
        return

    def destination(session_id):
        return (WebPushSessionTarget(type="session", sessionId=session_id) if session_id
                else WebPushNotificationCenterTarget(type="actions"))

    sends = []
    target = destination(next(iter(groups)) if len(groups) == 1 else None)
    if web is not None or user_id in _desktop_clients:
        payload = web_push_payload(
            title="MatoLoop wartet auf dich", body="Prüfe deine offenen Freigaben und Rückfragen.",
            tag="pending-requests", target=target,
        )
        if web is not None:
            sends.append(WebPushService.send(web, payload))
        if user_id in _desktop_clients:
            sends.append(_send_desktop_push(user_id, payload))
    if native is not None:
        sends.append(NativePushService.send(native, target, requests=set().union(*groups.values())))
    if await _send_pushes(user_id, sends):
        batch.requests.update(pending)


async def _deliver_push_batch(user_id: UUID, batch: _PushBatch) -> None:
    try:
        loop = asyncio.get_running_loop()
        while batch.notices or batch.requests:
            batch.block_changed.clear()
            delay = push_pause_remaining(user_id)
            if delay > 0:
                batch.catch_up |= bool(batch.notices)
                await _wait_for_push(batch, delay)
                continue
            if batch.requests:
                await _remind_pending_requests(user_id, batch)
                continue
            delay = 0 if batch.catch_up else batch.ready_at - loop.time()
            if delay > 0:
                await _wait_for_push(batch, delay)
            else:
                await _send_pending_push(user_id, batch.notices, batch=batch)
    except Exception:
        logger.exception("Deferred notification push delivery failed")
    finally:
        if _push_batches.get(user_id) is batch:
            _push_batches.pop(user_id)


class NotificationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    user_id: UUID
    kind: Annotated[str, Field(min_length=3, max_length=80, pattern=r"^[a-z][A-Za-z]*(?:\.[a-z][A-Za-z]*)+$")]
    title: Annotated[str, Field(min_length=1, max_length=240)]
    body: Annotated[str | None, Field(default=None, max_length=4_000)]
    deduplication_key: Annotated[str, Field(min_length=1, max_length=255)]
    session_id: UUID | None = None
    automation_run_id: UUID | None = None
    approval_id: UUID | None = None
    priority: NotificationPriority = "normal"

    @field_validator("title", "deduplication_key")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("value must not be blank")
        return normalized

    @field_validator("body")
    @classmethod
    def normalize_body(cls, value: str | None) -> str | None:
        return value.rstrip() or None if value is not None else None


class NotificationError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def run_notification_mode(run_id, session_id):
    # Read the accepted policy from the host input. It survives retries and
    # deleting the automation, which also deletes its AutomationRun rows.
    run = aliased(AgentRun, name="notification_run")
    prompt = aliased(Message, name="automation_input")
    return (
        select(prompt.provider_data["_matoloop"]["source"]["notificationMode"].as_string())
        .join(run, run.input_message_id == prompt.id)
        .where(run.id == run_id, run.session_id == session_id, run.automation_origin.is_(True))
    )


@dataclass(frozen=True, slots=True)
class SessionNotice:
    id: UUID | None
    kind: str
    title: str
    session_id: UUID
    message_id: UUID | None


class NotificationService:
    @staticmethod
    async def session_notices(
        db: AsyncSession, user_id: UUID, current_id: UUID, *scope,
        limit: int, since: datetime | None = None, through: datetime | None = None,
    ) -> list[SessionNotice]:
        """Unread references, never notification bodies or obsolete decisions."""
        approval = select(ApprovalRequest.id).where(
            ApprovalRequest.id == Notification.approval_id, ApprovalRequest.status == 'pending',
            ApprovalRequest.session_id == Notification.session_id, ApprovalRequest.user_id == user_id,
        ).exists()
        question = select(QuestionRequest.id).where(
            Notification.deduplication_key == 'question:' + cast(QuestionRequest.id, String),
            QuestionRequest.status == 'pending', QuestionRequest.session_id == Notification.session_id,
        ).exists()
        query = select(Notification.id, Notification.kind, ChatSession.title, Notification.session_id,
                       Notification.deduplication_key).join(ChatSession, ChatSession.id == Notification.session_id).where(
            Notification.user_id == user_id, ChatSession.user_id == user_id,
            Notification.session_id != current_id, ChatSession.parent_session_id.is_(None),
            ChatSession.session_type == 'chat', ~archived_session_clause(), ~deleted_session_clause(), *scope,
            Notification.kind.in_((*READ_ONCE_KINDS, 'agent.notice', 'automation.webhook')),
            (Notification.kind != 'approval.requested') | approval,
            (Notification.kind != 'question.requested') | question,
            Notification.read_at.is_(None),
        )
        if since is not None:
            query = query.where(Notification.created_at > since)
        if through is not None:
            query = query.where(Notification.created_at <= through)
        rows = await db.execute(query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit))
        notices = []
        for notice_id, kind, title, session_id, key in rows:
            message_id = None
            if kind == 'session.response' and key.startswith('message:'):
                try:
                    message_id = UUID(key.removeprefix('message:'))
                except ValueError:
                    pass  # A legacy notice still identifies the session, never guess its message.
            notices.append(SessionNotice(notice_id, kind, title, session_id, message_id))
        return notices

    @staticmethod
    async def create(
        db: AsyncSession, draft: NotificationDraft, *, created_at: datetime | None = None,
    ) -> UUID | None:
        if draft.approval_id is not None and await db.scalar(select(ApprovalRequest.id).where(
            ApprovalRequest.id == draft.approval_id, ApprovalRequest.user_id == draft.user_id,
        )) is None:
            raise NotificationError("notification.targetNotFound")
        if draft.session_id is not None:
            owned_session = await db.scalar(
                select(ChatSession.id)
                .where(
                    ChatSession.id == draft.session_id,
                    ChatSession.user_id == draft.user_id,
                )
                # Match foreign-key locks held by concurrent requests for this session.
                .with_for_update(read=True, key_share=True)
            )
            if owned_session is None:
                raise NotificationError("notification.targetNotFound")
            if draft.kind in SESSION_REQUEST_KINDS and session_is_present(draft.user_id, draft.session_id):
                return None
        if draft.automation_run_id is not None:
            owned_run = await db.scalar(
                select(AutomationRun.id)
                .join(Automation, Automation.id == AutomationRun.automation_id)
                .where(
                    AutomationRun.id == draft.automation_run_id,
                    Automation.user_id == draft.user_id,
                )
                .with_for_update()
            )
            if owned_run is None:
                raise NotificationError("notification.targetNotFound")
        notification_id = uuid4()
        statement = (
            insert(Notification)
            .values(
                id=notification_id, **draft.model_dump(),
                **({"created_at": created_at} if created_at is not None else {}),
            )
            .on_conflict_do_nothing(constraint="uq_notifications_user_deduplication_key")
            .returning(Notification.id)
        )
        notification_id = await db.scalar(statement)
        if notification_id is not None:
            record_change(db, draft.user_id, "notifications")
        return notification_id

    @staticmethod
    async def upsert_agent_notice(
        db: AsyncSession, draft: NotificationDraft, *, run_id: UUID,
    ) -> tuple[UUID | None, bool]:
        run = await db.scalar(select(AgentRun).join(ChatSession, ChatSession.id == AgentRun.session_id).where(
            AgentRun.id == run_id, ChatSession.user_id == draft.user_id,
        ).execution_options(populate_existing=True).with_for_update(of=AgentRun))
        if run is None:
            raise NotificationError("notification.targetNotFound")
        if run.notice_id is None:
            notification_id = await NotificationService.create(db, draft)
            if notification_id is not None:
                run.notice_id = notification_id
                await db.flush()
                return notification_id, True
        notification_id = await db.scalar(update(Notification).where(
            Notification.id == run.notice_id,
            Notification.user_id == draft.user_id,
            Notification.session_id == draft.session_id,
            Notification.kind == "agent.notice",
            Notification.deduplication_key == draft.deduplication_key,
        ).values(title=draft.title, body=draft.body, priority=draft.priority).returning(Notification.id))
        if notification_id is None:
            return None, False
        record_change(db, draft.user_id, "notifications")
        return notification_id, False

    @staticmethod
    async def create_for_approval(db: AsyncSession, approval: ApprovalRequest) -> UUID | None:
        return await NotificationService.create(db, NotificationDraft(
            user_id=approval.user_id,
            session_id=approval.session_id,
            approval_id=approval.id,
            kind="memory.approval" if approval.request_type == "memory_change" else "approval.requested",
            title=approval.title[:240], body=approval.summary[:4_000],
            deduplication_key=f"approval:{approval.id}",
        ), created_at=approval.created_at)

    @staticmethod
    async def create_for_question(db: AsyncSession, request: QuestionRequest) -> UUID | None:
        owner_id = await db.scalar(select(ChatSession.user_id).where(ChatSession.id == request.session_id))
        if owner_id is None:
            raise NotificationError("notification.targetNotFound")
        return await NotificationService.create(db, NotificationDraft(
            user_id=owner_id, session_id=request.session_id, kind="question.requested",
            title="Rückfrage vom Agenten", body=request.questions[0]["question"][:4_000],
            deduplication_key=f"question:{request.id}",
        ), created_at=request.created_at)

    @staticmethod
    async def _suppressed(db: AsyncSession, message: Message) -> bool:
        runtime_data = (message.provider_data or {}).get("_matoloop", {})
        run_id = runtime_data.get("runId") if isinstance(runtime_data, dict) else None
        if message.error_code or run_id is None:
            return False
        try:
            agent_run_id = UUID(str(run_id))
        except ValueError:
            agent_run_id = None
        mode = await db.scalar(run_notification_mode(agent_run_id, message.session_id)) if agent_run_id else None
        if mode == "errors_only":
            return True
        suppressors = ("notify",) if mode == "always" else ("notify", "silence")
        return await db.scalar(select(Message.id).where(
            Message.session_id == message.session_id,
            Message.role == "tool",
            Message.provider_data["_matoloop"]["runId"].as_string() == run_id,
            Message.provider_data["_matoloop"]["toolName"].as_string().in_(suppressors),
            Message.provider_data["_matoloop"]["suppressResponseNotification"].as_boolean().is_(True),
        ).limit(1)) is not None

    @staticmethod
    async def create_for_message(db: AsyncSession, message: Message) -> UUID | None:
        session = await db.scalar(
            select(ChatSession).where(ChatSession.id == message.session_id)
            .execution_options(populate_existing=True).with_for_update()
        )
        if (
            session is None or session.parent_session_id is not None
            or session.session_type != "chat"
            or (session.last_read_at is not None and session.last_read_at >= message.created_at)
            or session_is_present(session.user_id, session.id)
        ):
            return None
        if await NotificationService._suppressed(db, message):
            return None
        return await NotificationService.create(
            db,
            NotificationDraft(
                user_id=session.user_id, session_id=session.id, kind="session.response",
                title=f"{'Antwort fehlgeschlagen' if message.error_code else 'Neue Antwort'}: {session.title}"[:240],
                body=(
                    "Der Agent-Auftrag konnte nicht abgeschlossen werden. Details stehen in der Session."
                    # ponytail: snapshots retain at most 4,000 source characters; read source messages if more is needed.
                    if message.error_code else canonical_assistant_content(message.content).rstrip()[:4_000]
                    or "Die Antwort ist in der Session verfügbar."
                ),
                deduplication_key=f"message:{message.id}",
            ),
            # Use the source timestamp so the existing through-message read boundary stays exact.
            created_at=message.created_at,
        )

    @staticmethod
    async def deliver_after_commit(notification_id: UUID, *, silent: bool = False) -> None:
        async with AsyncSessionFactory() as db:
            item = await db.get(Notification, notification_id)
            if item and item.kind == "agent.notice" and item.deduplication_key.startswith("tool:"):
                if await NotificationService._deliver_siri(db, notification_id, notice=item):
                    return
        if item is not None:
            await NotificationService._dispatch_push(item, silent=silent)

    @staticmethod
    async def _deliver_siri(db: AsyncSession, result_id: UUID, *, notice: Notification | None = None) -> bool:
        # A tool notice replaces the automatic completion. Claim the same destination for either path.
        meta = Message.provider_data["_matoloop"]
        match = AgentRun.result_message_id == result_id
        if notice is not None:
            match = and_(AgentRun.id == UUID(notice.deduplication_key[5:]), AgentRun.notice_id == notice.id)
        prompt = await db.scalar(select(Message).join(AgentRun, AgentRun.input_message_id == Message.id).where(
            match, AgentRun.session_id == Message.session_id,
            Message.role == "user", meta["requestId"].as_string() == AgentRun.id.cast(String),
            meta["siriReply"].as_string().is_not(None),
        ).with_for_update(of=Message))
        if prompt is None:
            return False
        data = prompt.provider_data["_matoloop"]
        device = data["siriReply"]
        if device in ("off", "claimed"):
            return True
        if notice is None:
            answer = await db.get(Message, result_id)
            if not answer or answer.session_id != prompt.session_id or await NotificationService._suppressed(db, answer):
                return True
        owner = await db.scalar(select(ChatSession.user_id).where(
            ChatSession.id == prompt.session_id, ChatSession.parent_session_id.is_(None),
            ChatSession.session_type == "chat", ~deleted_session_clause(),
        ))
        if not owner:
            return True
        # Claim before network I/O. Even a failed or stale destination never falls back to broadcast.
        prompt.provider_data = {**prompt.provider_data, "_matoloop": {**data, "siriReply": "claimed"}}
        session_id = prompt.session_id
        await db.commit()
        await NativePushService.send_siri_reply(owner, UUID(device), session_id, result_id, notice=notice is not None)
        return True

    @staticmethod
    async def deliver_message_after_commit(message_id: UUID | None) -> None:
        if message_id is None:
            return
        async with AsyncSessionFactory() as db:
            if await NotificationService._deliver_siri(db, message_id):
                return
            item = await db.scalar(select(Notification).where(
                Notification.deduplication_key == f"message:{message_id}",
                Notification.kind == "session.response", Notification.read_at.is_(None),
            ))
        if item is not None:
            await NotificationService._dispatch_push(item)

    @staticmethod
    async def deliver_request_after_commit(user_id: UUID, request_id: UUID, notification_id: UUID | None) -> None:
        # A visible chat can prevent an inbox notice from being created. The request
        # is still pending even if the client became inactive before this commit.
        if notification_id is None or push_pause_remaining(user_id):
            _batch_for(user_id).requests.add(request_id)
        else:
            await NotificationService.deliver_after_commit(notification_id)

    @staticmethod
    async def _dispatch_push(item: Notification, *, silent: bool = False) -> None:
        if item.read_at is not None:
            return
        user_id = item.user_id
        if item.kind in IMMEDIATE_PUSH_KINDS:
            if push_pause_remaining(user_id) or await _send_pending_push(user_id, {item.id: silent}):
                request_id = item.approval_id or UUID(item.deduplication_key.removeprefix("question:"))
                _batch_for(user_id).requests.add(request_id)
            return
        batch = _batch_for(user_id)
        batch.catch_up |= bool(push_pause_remaining(user_id))
        if not batch.notices:
            batch.ready_at = asyncio.get_running_loop().time() + PUSH_BATCH_SECONDS
        batch.notices[item.id] = batch.notices.get(item.id, True) and silent

    @staticmethod
    def push_block_changed(user_id: UUID) -> None:
        if batch := _push_batches.get(user_id):
            batch.catch_up |= bool(batch.notices and push_pause_remaining(user_id))
            batch.block_changed.set()

    @staticmethod
    def schedule_push_sync(user_id: UUID) -> None:
        # Coalesce read bursts, but don't lose a change while an earlier hint is in flight.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        _sync_needed.add(user_id)
        if user_id in _push_syncs:
            return

        async def sync():
            try:
                while user_id in _sync_needed:
                    await asyncio.sleep(3)
                    _sync_needed.discard(user_id)
                    delivery = await NativePushService.prepare_delivery(user_id)
                    if delivery:
                        await NativePushService.send(delivery, None, sync=True)
            finally:
                _push_syncs.pop(user_id, None)

        _push_syncs[user_id] = loop.create_task(sync())

    @staticmethod
    async def stop_pushes() -> None:
        tasks = [batch.task for batch in _push_batches.values() if batch.task is not None]
        tasks.extend(_push_syncs.values())
        _sync_needed.clear()
        _push_syncs.clear()
        _push_batches.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def mark_session_read(
        db: AsyncSession, user_id: UUID, session_id: UUID, through: datetime | None,
    ) -> None:
        if through is not None:
            await db.execute(delete(Notification).where(
                Notification.user_id == user_id, Notification.session_id == session_id,
                Notification.kind == "session.response", Notification.created_at <= through,
            ))
        seen_at = datetime.now(UTC)
        await db.execute(delete(Notification).where(
            Notification.user_id == user_id, Notification.session_id == session_id,
            Notification.kind.in_(SESSION_REQUEST_KINDS), Notification.created_at <= seen_at,
        ))
        await db.execute(update(Notification).where(
            Notification.user_id == user_id, Notification.session_id == session_id,
            Notification.kind.not_in(READ_ONCE_KINDS), Notification.read_at.is_(None),
            Notification.created_at <= seen_at,
        ).values(read_at=seen_at))

    @staticmethod
    async def delete(db: AsyncSession, user_id: UUID, notification_id: UUID) -> None:
        deleted = await db.scalar(delete(Notification).where(
            Notification.id == notification_id, Notification.user_id == user_id,
        ).returning(Notification.id))
        if deleted is None:
            raise NotificationError("notification.notFound")

    @staticmethod
    async def list_page(
        db: AsyncSession,
        user_id: UUID,
        *,
        page_size: int,
        cursor: tuple[datetime, UUID] | None = None,
    ) -> list[Notification]:
        statement = (
            select(Notification)
            .options(
                selectinload(Notification.automation_run).selectinload(
                    AutomationRun.automation
                )
            )
            .where(Notification.user_id == user_id)
        )
        if cursor is not None:
            created_at, notification_id = cursor
            statement = statement.where(
                or_(
                    Notification.created_at < created_at,
                    and_(
                        Notification.created_at == created_at,
                        Notification.id < notification_id,
                    ),
                )
            )
        return list(
            (
                await db.scalars(
                    statement.order_by(
                        Notification.created_at.desc(), Notification.id.desc()
                    ).limit(page_size + 1)
                )
            ).all()
        )

    @staticmethod
    async def unread_count(db: AsyncSession, user_id: UUID) -> int:
        return int(
            await db.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            )
            or 0
        )

    @staticmethod
    async def mark_read(
        db: AsyncSession, user_id: UUID, notification_id: UUID
    ) -> Notification | None:
        await db.scalar(
            select(UserAccount.id).where(UserAccount.id == user_id).with_for_update()
        )
        item = await db.scalar(
            select(Notification)
            .options(
                selectinload(Notification.automation_run).selectinload(
                    AutomationRun.automation
                )
            )
            .where(Notification.id == notification_id, Notification.user_id == user_id)
            .with_for_update()
        )
        if item is None:
            return None
        if item.kind in READ_ONCE_KINDS:
            await db.delete(item)
            await db.flush()
            return None
        if item.read_at is None:
            item.read_at = datetime.now(UTC)
        return item

    @staticmethod
    async def mark_all_read(db: AsyncSession, user_id: UUID) -> int:
        await db.scalar(
            select(UserAccount.id).where(UserAccount.id == user_id).with_for_update()
        )
        result = await db.execute(
            update(Notification)
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            .values(read_at=func.now())
        )
        await db.execute(delete(Notification).where(
            Notification.user_id == user_id,
            Notification.kind.in_(READ_ONCE_KINDS), Notification.read_at.is_not(None),
        ))
        return int(result.rowcount or 0)

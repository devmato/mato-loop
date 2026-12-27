from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import String, and_, cast, delete, func, literal, or_, select, tuple_, update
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
from mato_loop_backend.push_content import (
    Snapshot,
    notification_request_id,
    pending_requests,
    request_snapshot,
)
from mato_loop_backend.sessions.presence import (
    desktop_paused,
    push_pause_remaining,
    session_is_present,
)
from mato_loop_backend.sessions.state import archived_session_clause, deleted_session_clause
from mato_loop_backend.web_push import (
    WebPushMemoryApprovalTarget,
    WebPushNotificationCenterTarget,
    WebPushPayload,
    WebPushService,
    WebPushSessionTarget,
    web_push_payload,
)

SESSION_REQUEST_KINDS = ("approval.requested", "question.requested")
READ_ONCE_KINDS = ("session.response", *SESSION_REQUEST_KINDS)
NOTICE_BODY_KINDS = ("agent.notice", "automation.webhook", "automation.notice")
IMMEDIATE_PUSH_KINDS = (*SESSION_REQUEST_KINDS, "memory.approval")
logger = logging.getLogger(__name__)


@dataclass
class _PushBatch:
    ios_session: UUID | None = None
    notices: dict[UUID, bool] = field(default_factory=dict)
    requests: set[UUID] = field(default_factory=set)
    block_changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


_push_batches: dict[tuple[UUID, UUID | None], _PushBatch] = {}
_push_syncs: dict[UUID, asyncio.Task] = {}
_sync_needed: set[UUID] = set()


@dataclass(frozen=True)
class DesktopNotice:
    notification_id: UUID | None
    request_id: UUID | None = None


_desktop_clients: dict[UUID, set[asyncio.Queue[DesktopNotice]]] = {}


@asynccontextmanager
async def desktop_pushes(user_id: UUID) -> AsyncIterator[asyncio.Queue[DesktopNotice]]:
    # Live only: preview contents must not enter the change stream replay history.
    queue: asyncio.Queue[DesktopNotice] = asyncio.Queue(maxsize=32)
    clients = _desktop_clients.setdefault(user_id, set())
    clients.add(queue)
    try:
        yield queue
    finally:
        clients.remove(queue)
        if not clients:
            del _desktop_clients[user_id]


def _send_desktop_notice(user_id: UUID, notice: DesktopNotice) -> None:
    # Window focus is local to each desktop, independent of the account's push pause.
    for queue in _desktop_clients.get(user_id, ()):
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(notice)


def _batch_for(user_id: UUID, ios_session: UUID | None) -> _PushBatch:
    # A phone-originated run can become deliverable while desktop work continues.
    key = (user_id, ios_session)
    batch = _push_batches.get(key)
    if batch is None:
        batch = _push_batches[key] = _PushBatch(ios_session=ios_session)
        batch.task = asyncio.create_task(_deliver_push_batch(user_id, batch))
    return batch


def notification_target(item: Notification) -> WebPushSessionTarget | WebPushMemoryApprovalTarget | None:
    if item.kind == "memory.approval" and item.approval_id is not None:
        return WebPushMemoryApprovalTarget(
            type="memoryApproval", approvalId=item.approval_id, sessionId=item.session_id,
        )
    if item.session_id:
        return WebPushSessionTarget(
            type="session", sessionId=item.session_id, approvalId=item.approval_id,
            questionId=notification_request_id(item) if item.kind == "question.requested" else None,
        )
    return None


def _notification_push_payload(
    item: Notification, *, silent: bool = False, preview: Snapshot | None = None,
) -> WebPushPayload:
    # Request notices contain inbox text, not necessarily suitable for a lock screen.
    title = (preview.title or "MatoLoop") if preview else notification_title(item.title, item.priority)
    body = (preview.body or preview.fallback) if preview else item.body
    return web_push_payload(
        title=title, body=body, tag=f"notification:{item.id}",
        notification_id=item.id, silent=silent,
        target=notification_target(item),
    )


async def _wait_for_push(batch: _PushBatch, delay: float) -> None:
    try:
        await asyncio.wait_for(batch.block_changed.wait(), timeout=delay)
    except TimeoutError:
        pass


async def _prepare_pushes(user_id: UUID, ios_session: UUID | None):
    if ios_session and desktop_paused(user_id):
        return None, await NativePushService.prepare_delivery(user_id)
    return await asyncio.gather(WebPushService.prepare_delivery(user_id), NativePushService.prepare_delivery(user_id))


async def _send_pushes(user_id: UUID, sends: Sequence[Awaitable[bool | NativePushResult]],
                       ios_session: UUID | None) -> bool:
    # A client can regain focus during per-device validation. Never replay a partial send.
    results = await asyncio.gather(*sends)
    if any(result.attempted if isinstance(result, NativePushResult) else result for result in results):
        return False
    return any(isinstance(r, NativePushResult) and r.deferred for r in results) or bool(push_pause_remaining(user_id, ios_session))


async def _send_pending_push(
    user_id: UUID, notices: dict[UUID, bool], *, ios_session: UUID | None = None,
) -> bool:
    """Return true only when presence deferred all delivery attempts."""
    web, native = await _prepare_pushes(user_id, ios_session)
    if web is None and native is None:
        return False
    previews: dict[UUID, Snapshot] = {}
    groups: dict[WebPushSessionTarget | WebPushMemoryApprovalTarget | None, list[Notification]] = {}
    async with AsyncSessionFactory() as db:
        items = (await db.scalars(select(Notification).outerjoin(ChatSession).where(
            Notification.user_id == user_id, Notification.id.in_(notices), Notification.read_at.is_(None),
            or_(Notification.session_id.is_(None), ~deleted_session_clause()),
        ))).all()
        for item in items:
            if web is not None and item.kind in IMMEDIATE_PUSH_KINDS:
                ref = notification_request_id(item)
                preview = await request_snapshot(db, user_id, {ref}) if ref else None
                if not preview or preview.session_id != item.session_id:
                    continue
                previews[item.id] = preview
            groups.setdefault(notification_target(item), []).append(item)
    if not groups:
        return False
    if push_pause_remaining(user_id, ios_session):
        return True
    center_target = WebPushNotificationCenterTarget(type="actions")
    sends = []
    for target, group in groups.items():
        silent = all(notices[item.id] for item in group)
        if web is not None:
            if len(group) == 1:
                payload = _notification_push_payload(group[0], silent=silent, preview=previews.get(group[0].id))
            else:
                payload = web_push_payload(
                    title=f"{len(group)} neue Session-Hinweise",
                    body="Öffne MatoLoop, um die ungelesenen Hinweise zu sehen.",
                    tag=f"session-responses:{group[0].session_id}", target=target or center_target, silent=silent,
                )
            sends.append(WebPushService.send(web, payload))
        if native is not None:
            sends.append(NativePushService.send(native, target or center_target, silent=silent,
                                                notices={item.id for item in group}, ios_session=ios_session))
    return await _send_pushes(user_id, sends, ios_session)


async def _remind_pending_requests(user_id: UUID, batch: _PushBatch) -> None:
    # Reading a chat can delete the notice without resolving the underlying request.
    pending = batch.requests.copy()
    web, native = await _prepare_pushes(user_id, batch.ios_session)
    if web is None and native is None:
        batch.requests.difference_update(pending)
        return
    async with AsyncSessionFactory() as db:
        requests = list(await db.execute(pending_requests(user_id, pending)))
    if push_pause_remaining(user_id, batch.ios_session) or batch.block_changed.is_set() or pending != batch.requests:
        return
    batch.requests.clear()
    if not requests:
        return

    sends = []
    # A combined reminder cannot navigate to a particular pending request.
    for request_id, session_id, request_type in requests:
        if request_type == "memory_change":
            target = WebPushMemoryApprovalTarget(type="memoryApproval", sessionId=session_id, approvalId=request_id)
        else:
            target = WebPushSessionTarget(
                type="session", sessionId=session_id,
                questionId=request_id if request_type == "question" else None,
                approvalId=None if request_type == "question" else request_id,
            )
        if web is not None:
            payload = web_push_payload(
                title="MatoLoop wartet auf dich",
                body="Rückfrage in MatoLoop öffnen." if request_type == "question" else "Freigabe in MatoLoop prüfen.",
                tag=f"pending-request:{request_id}", target=target,
            )
            sends.append(WebPushService.send(web, payload))
        if native is not None:
            sends.append(NativePushService.send(native, target, requests={request_id},
                                                ios_session=batch.ios_session))
    if await _send_pushes(user_id, sends, batch.ios_session):
        batch.requests.update(pending)


async def _deliver_push_batch(user_id: UUID, batch: _PushBatch) -> None:
    try:
        while batch.notices or batch.requests:
            batch.block_changed.clear()
            delay = push_pause_remaining(user_id, batch.ios_session)
            if delay > 0:
                # Only bridge the last foreground heartbeat. A renewed lease means
                # the app stayed open; do not replay old replies when it closes.
                if batch.ios_session is None and desktop_paused(user_id):
                    batch.notices.clear()
                    if not batch.requests:
                        break
                held = set(batch.notices)
                await _wait_for_push(batch, delay)
                if held and not batch.block_changed.is_set() and push_pause_remaining(user_id, batch.ios_session):
                    for notice_id in held:
                        batch.notices.pop(notice_id, None)
                continue
            if batch.notices:
                notices, batch.notices = batch.notices, {}
                if await _send_pending_push(user_id, notices, ios_session=batch.ios_session):
                    # Preserve newer updates queued while subscriptions were being checked.
                    for notice_id, silent in notices.items():
                        batch.notices.setdefault(notice_id, silent)
            else:
                await _remind_pending_requests(user_id, batch)
    except Exception:
        logger.exception("Deferred notification push delivery failed")
    finally:
        key = (user_id, batch.ios_session)
        if _push_batches.get(key) is batch:
            _push_batches.pop(key)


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
    created_at: datetime | None = None


class NotificationService:
    @staticmethod
    async def session_notices(
        db: AsyncSession, user_id: UUID, current_id: UUID, *scope,
        limit: int, since: datetime | None = None, through: datetime | None = None,
        results: set[UUID] | None = None, before: tuple[datetime, UUID] | None = None,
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
        owned = (ChatSession.user_id == user_id, ChatSession.id != current_id, ChatSession.parent_session_id.is_(None),
                 ChatSession.session_type == 'chat', ~archived_session_clause(), ~deleted_session_clause())
        query = select(Notification.id, Notification.kind, ChatSession.title, Notification.session_id,
                       Notification.deduplication_key, Notification.created_at).join(ChatSession, ChatSession.id == Notification.session_id).where(
            Notification.user_id == user_id, *owned, *scope,
            Notification.kind.in_((*READ_ONCE_KINDS, *NOTICE_BODY_KINDS)),
            (Notification.kind != 'approval.requested') | approval,
            (Notification.kind != 'question.requested') | question,
            Notification.read_at.is_(None),
        )
        if since is not None:
            query = query.where(Notification.created_at > since)
        if through is not None:
            query = query.where(Notification.created_at <= through)
        if results is not None:
            # A live result is keyed by its committed message, not by whether a
            # visible client suppressed, dismissed or already read its push.
            if since is not None:
                query = query.where(Notification.kind != 'session.response')
            else:
                query = query.where(Notification.deduplication_key.not_in([f'message:{key}' for key in results]))
            if results:
                query = query.union_all(select(
                    Message.id, literal('session.response'), ChatSession.title, Message.session_id,
                    literal('message:') + cast(Message.id, String), Message.created_at,
                ).join(ChatSession, ChatSession.id == Message.session_id).where(
                    *owned, *scope, Message.id.in_(results), Message.role == 'assistant',
                ))
        source = query.subquery()
        page = select(source)
        if before is not None:
            page = page.where(tuple_(source.c.created_at, source.c.id) < before)
        rows = await db.execute(page.order_by(source.c.created_at.desc(), source.c.id.desc()).limit(limit))
        notices = []
        for notice_id, kind, title, session_id, key, created_at in rows:
            message_id = None
            if kind == 'session.response' and key.startswith('message:'):
                try:
                    message_id = UUID(key.removeprefix('message:'))
                except ValueError:
                    pass  # A legacy notice still identifies the session, never guess its message.
            notices.append(SessionNotice(notice_id, kind, title, session_id, message_id, created_at))
        return notices

    @staticmethod
    async def create(
        db: AsyncSession, draft: NotificationDraft, *, created_at: datetime | None = None,
        interaction_id: UUID | None = None,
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
                # Another visible tab suppresses push, not an active voice conversation.
                if interaction_id:
                    record_change(db, draft.user_id, 'voice_request', interaction_id)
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
    async def resolve_request(db: AsyncSession, request: ApprovalRequest | QuestionRequest) -> None:
        # A visible source chat may have suppressed the notice, or the owner already read it.
        prefix = "approval" if isinstance(request, ApprovalRequest) else "question"
        owner = select(ChatSession.user_id).where(ChatSession.id == request.session_id).scalar_subquery()
        await db.execute(delete(Notification).where(
            Notification.user_id == owner,
            Notification.session_id == request.session_id,
            Notification.kind == f"{prefix}.requested",
            Notification.deduplication_key == f"{prefix}:{request.id}",
        ))

    @staticmethod
    async def create_for_approval(db: AsyncSession, approval: ApprovalRequest) -> UUID | None:
        return await NotificationService.create(db, NotificationDraft(
            user_id=approval.user_id,
            session_id=approval.session_id,
            approval_id=approval.id,
            kind="memory.approval" if approval.request_type == "memory_change" else "approval.requested",
            title=approval.title[:240], body=approval.summary[:4_000],
            deduplication_key=f"approval:{approval.id}",
        ), created_at=approval.created_at, interaction_id=approval.id)

    @staticmethod
    async def create_for_question(db: AsyncSession, request: QuestionRequest) -> UUID | None:
        owner_id = await db.scalar(select(ChatSession.user_id).where(ChatSession.id == request.session_id))
        if owner_id is None:
            raise NotificationError("notification.targetNotFound")
        return await NotificationService.create(db, NotificationDraft(
            user_id=owner_id, session_id=request.session_id, kind="question.requested",
            title="Rückfrage vom Agenten", body=request.questions[0]["question"][:4_000],
            deduplication_key=f"question:{request.id}",
        ), created_at=request.created_at, interaction_id=request.id)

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
        if session is None or session.parent_session_id is not None or session.session_type != "chat":
            return None
        if await NotificationService._suppressed(db, message):
            return None
        record_change(db, session.user_id, 'voice_result', message.id)
        # iOS may have suspended before reporting background. Keep an unread
        # notice until the live chat actually acknowledges this message.
        if ((session.last_read_at is not None and session.last_read_at >= message.created_at)
                or session_is_present(session.user_id, session.id, desktop_only=True)):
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
    async def deliver_after_commit(notification_id: UUID, *, silent: bool = False, ios_session: UUID | None = None) -> None:
        async with AsyncSessionFactory() as db:
            item = await db.get(Notification, notification_id)
            if item and item.kind == "agent.notice" and item.deduplication_key.startswith("tool:"):
                origin = await NotificationService._route_reply(db, notification_id, notice=item)
                if origin == "siri":
                    return
                if origin == "ios":
                    ios_session = item.session_id
        if item is not None:
            await NotificationService._dispatch_push(item, silent=silent, ios_session=ios_session)

    @staticmethod
    async def _route_reply(db: AsyncSession, result_id: UUID, *, notice: Notification | None = None) -> Literal["siri", "ios"] | None:
        # A tool notice replaces the automatic completion. Claim the same destination for either path.
        meta = Message.provider_data["_matoloop"]
        match = AgentRun.result_message_id == result_id
        if notice is not None:
            match = and_(AgentRun.id == UUID(notice.deduplication_key[5:]), AgentRun.notice_id == notice.id)
        prompt = await db.scalar(select(Message).join(AgentRun, AgentRun.input_message_id == Message.id).where(
            match, AgentRun.session_id == Message.session_id,
            Message.role == "user", meta["requestId"].as_string() == AgentRun.id.cast(String),
            or_(meta["siriReply"].as_string().is_not(None), meta["iosOrigin"].as_boolean().is_(True)),
        ).with_for_update(of=Message))
        if prompt is None:
            return None
        data = prompt.provider_data["_matoloop"]
        if "siriReply" not in data:
            return "ios"
        device = data["siriReply"]
        if device in ("off", "claimed"):
            return "siri"
        if notice is None:
            answer = await db.get(Message, result_id)
            if not answer or answer.session_id != prompt.session_id or await NotificationService._suppressed(db, answer):
                return "siri"
        owner = await db.scalar(select(ChatSession.user_id).where(
            ChatSession.id == prompt.session_id, ChatSession.parent_session_id.is_(None),
            ChatSession.session_type == "chat", ~deleted_session_clause(),
        ))
        if not owner:
            return "siri"
        # Claim before network I/O. Even a failed or stale destination never falls back to broadcast.
        prompt.provider_data = {**prompt.provider_data, "_matoloop": {**data, "siriReply": "claimed"}}
        session_id = prompt.session_id
        await db.commit()
        await NativePushService.send_siri_reply(owner, UUID(device), session_id, result_id, notice=notice is not None)
        return "siri"

    @staticmethod
    async def deliver_message_after_commit(message_id: UUID | None) -> None:
        if message_id is None:
            return
        async with AsyncSessionFactory() as db:
            origin = await NotificationService._route_reply(db, message_id)
            if origin == "siri":
                return
            item = await db.scalar(select(Notification).where(
                Notification.deduplication_key == f"message:{message_id}",
                Notification.kind == "session.response", Notification.read_at.is_(None),
            ))
        if item is not None:
            await NotificationService._dispatch_push(item, ios_session=item.session_id if origin == "ios" else None)

    @staticmethod
    async def request_ios_session(db: AsyncSession, session_id: UUID, prompt: Message | None,
                                  parent_run_id: UUID | None) -> UUID | None:
        if parent_run_id is not None:
            prompt = await db.scalar(select(Message).join(AgentRun, AgentRun.input_message_id == Message.id).where(
                AgentRun.id == parent_run_id, AgentRun.session_id == session_id,
            ))
        if prompt and prompt.session_id == session_id and (prompt.provider_data or {}).get("_matoloop", {}).get("iosOrigin") is True:
            return session_id
        return None

    @staticmethod
    async def deliver_request_after_commit(user_id: UUID, request_id: UUID, notification_id: UUID | None,
                                           *, ios_session: UUID | None = None) -> None:
        # A visible chat can prevent an inbox notice from being created. The request
        # is still pending even if the client became inactive before this commit.
        if notification_id is None or push_pause_remaining(user_id, ios_session):
            if notification_id is not None:
                _send_desktop_notice(user_id, DesktopNotice(notification_id, request_id))
            _batch_for(user_id, ios_session).requests.add(request_id)
        else:
            await NotificationService.deliver_after_commit(notification_id, ios_session=ios_session)

    @staticmethod
    async def _dispatch_push(item: Notification, *, silent: bool = False, ios_session: UUID | None = None) -> None:
        if item.read_at is not None:
            return
        user_id = item.user_id
        visible = item.session_id and session_is_present(user_id, item.session_id)
        if not silent and not visible:
            _send_desktop_notice(user_id, DesktopNotice(item.id))
        paused = push_pause_remaining(user_id, ios_session)
        if item.kind in IMMEDIATE_PUSH_KINDS:
            if paused or await _send_pending_push(user_id, {item.id: silent}, ios_session=ios_session):
                if request_id := notification_request_id(item):
                    _batch_for(user_id, ios_session).requests.add(request_id)
            return
        if paused:
            # A first reply can beat both the new chat's presence report and the
            # phone's background signal. Keep it only for the current mobile lease.
            if ios_session is None and (not visible or desktop_paused(user_id)):
                return
            if item.kind not in ("session.response", "agent.notice") or (
                visible and session_is_present(user_id, item.session_id, desktop_only=True)
            ):
                return
        batch = _batch_for(user_id, ios_session)
        batch.notices[item.id] = batch.notices.get(item.id, True) and silent

    @staticmethod
    def push_block_changed(user_id: UUID) -> None:
        for (owner, _), batch in _push_batches.items():
            if owner == user_id:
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
                await asyncio.sleep(3)
                while user_id in _sync_needed:
                    _sync_needed.discard(user_id)
                    delivery = await NativePushService.prepare_delivery(user_id)
                    if delivery:
                        result = await NativePushService.send(delivery, None, sync=True)
                        # One fan-out covers every device on this account. Keep at most one
                        # pending hint during the cooldown; visible alerts never wait here.
                        if result.attempted:
                            del delivery
                            await asyncio.sleep(20 * 60)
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
    async def unread_ids(db: AsyncSession, user_id: UUID, ids: set[UUID]) -> set[UUID]:
        return set(await db.scalars(select(Notification.id).outerjoin(ChatSession).where(
            Notification.id.in_(ids), Notification.user_id == user_id, Notification.read_at.is_(None),
            Notification.session_id.is_(None) | ~deleted_session_clause(),
        )))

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

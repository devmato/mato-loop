from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import String, cast, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    Notification,
    QuestionRequest,
    VoiceConnection,
    VoiceDelegation,
)


@dataclass(frozen=True, slots=True)
class InteractionTask:
    """A background run is only observed, never attached as a voice delegation."""

    id: UUID
    run_id: UUID
    source_session_id: UUID
    user_id: UUID
    session_title: str = ''
    notice_since: datetime | None = None
    visible_requests: frozenset[UUID] = frozenset()

    @property
    def prefix(self) -> str:
        return f'In „{self.session_title}“: ' if self.session_title else ''


def _visible(model, user_id, since, visible_requests):
    # Presence suppresses only the exact request's notification. Never infer
    # permission from an absent notice or a notice for a sibling request.
    approval = model is ApprovalRequest
    return (model.id.in_(visible_requests) & (model.created_at > since)) | select(Notification.id).where(
        Notification.user_id == user_id, Notification.session_id == model.session_id,
        Notification.read_at.is_(None), Notification.created_at > since,
        Notification.kind == ('approval.requested' if approval else 'question.requested'),
        Notification.approval_id == model.id if approval else Notification.deduplication_key == 'question:' + cast(model.id, String),
    ).exists()


async def bound_task(db, live, session_id, *, lock=False) -> InteractionTask | None:
    """Recheck the original destination. Never fall back to another pending request."""
    from mato_loop_backend.providers.base import ProviderError
    from mato_loop_backend.sessions.service import SessionServiceError
    from mato_loop_backend.voice import context, delegation
    from mato_loop_backend.voice.service import owned_chat, resolve

    if not session_id or (session_id != live.session_id and live.focus):
        return None
    if session_id == live.session_id:
        session = await db.get(ChatSession, session_id)
        if not session or session.parent_session_id or session.user_id != live.user_id:
            return None
        return _local_task(await active_session_task(db, session, lock=lock), live)
    try:
        session = await owned_chat(db, session_id, live.user_id, lock=lock)
        if session.parent_session_id or await active_connection(db, session_id):
            return None
        run = await delegation.current_run(db, session_id)
        if not run or run.status not in ('running', 'waiting_input', 'waiting_approval'):
            return None
        _, _, _, binding, _ = await resolve(db, session, live.model_id)
    except (SessionServiceError, ProviderError):
        return None
    title = context.clean(session.title, 80)
    if not title or binding != live.binding:
        return None
    return InteractionTask(run.id, run.id, session.id, live.user_id, title, live.notice_since,
                           frozenset(live.visible_requests))


def _local_task(task, live) -> InteractionTask | None:
    if task and task.active and task.run_id and task.source_session_id == live.session_id and task.user_id == live.user_id:
        return InteractionTask(task.id, task.run_id, task.source_session_id, task.user_id)
    return None


async def interaction_task(db, live, active_task) -> InteractionTask | None:
    """Keep the floor for a bound prompt, then prefer this chat to unread background requests."""
    from mato_loop_backend.messaging.questions import MessagingQuestionEnvelope
    from mato_loop_backend.voice.questions import bound_question

    local = _local_task(active_task, live)
    spoken = live.active_voice_approval or (live.repeat_approval and live.repeat_approval[0])
    if spoken and (live.repeat_approval or live.spoken_approval_id):
        task = await bound_task(db, live, spoken.session_id)
        if task and task.id == spoken.task_id and await pending(db, task, ApprovalRequest, request_id=spoken.approval_id):
            return task
        live.active_voice_approval = live.repeat_approval = None
    if isinstance(state := live.question, MessagingQuestionEnvelope):
        task, _ = await bound_question(db, live, state)
        if task:
            return task
        if live.pending_reply and live.pending_reply.origin in {'question', 'confirmation'}:
            live.pending_reply = None
        live.question = live.confirmation = None
        live.confirm_until = 0

    async def waiting(task):
        if task and (await pending(db, task, ApprovalRequest, exclude=live.notified_approvals) or await pending(
                db, task, QuestionRequest, exclude=live.notified_questions)):
            live.active_voice_approval = None  # An expired binding must not shadow a new prompt.
            return True
        return False

    if await waiting(local):
        return local
    if not live.notices_pending or live.focus or live.question or live.confirmation or live.pending_reply:
        return None
    ids = live.visible_requests.copy()
    candidates = union_all(*(select(model.id, model.session_id, model.created_at).join(
        ChatSession, ChatSession.id == model.session_id,
    ).where(
        model.status == 'pending', model.session_id != live.session_id, ChatSession.user_id == live.user_id,
        ChatSession.parent_session_id.is_(None), _visible(model, live.user_id, live.notice_since, ids),
    ) for model in (ApprovalRequest, QuestionRequest))).order_by('created_at', 'id')
    sessions = {}
    for request_id, session_id, _ in await db.execute(candidates):
        ids.discard(request_id)
        if request_id not in live.notified_questions and request_id not in live.notified_approvals:
            sessions[session_id] = None
    live.visible_requests.difference_update(ids)
    for session_id in sessions:
        task = await bound_task(db, live, session_id)
        if await waiting(task):
            return task
    return None


async def pending(db, task, model: type[ApprovalRequest] | type[QuestionRequest], *, request_id=None, exclude=None, lock=False):
    """Both interaction types belong to the origin session but may wait on a child run."""
    from mato_loop_backend.agent.subagents import parent_run_for_child

    if not task:
        return None
    approval = model is ApprovalRequest
    query = select(model, AgentRun.session_id, ChatSession.parent_session_id).join(
        AgentRun, AgentRun.id == model.run_id,
    ).join(ChatSession, ChatSession.id == AgentRun.session_id).where(
        model.session_id == task.source_session_id, model.status == 'pending', ChatSession.user_id == task.user_id,
        AgentRun.automation_origin.is_(False), AgentRun.parent_run_id.is_(None),
        AgentRun.status == ('waiting_approval' if approval else 'waiting_input'),
    ).order_by(model.created_at, model.id)
    if task.notice_since is not None:
        query = query.where(_visible(model, task.user_id, task.notice_since, task.visible_requests))
    if approval:
        query = query.where(model.user_id == task.user_id, model.request_type == 'agent_action', model.action_kind != 'terminal_command')
    if request_id:
        query = query.where(model.id == request_id)
    if exclude:
        query = query.where(model.id.not_in(exclude))
    if lock:
        query = query.with_for_update(of=model)
    for request, session_id, parent_id in await db.execute(query.execution_options(populate_existing=True)):
        if request.run_id == task.run_id and session_id == task.source_session_id:
            return request
        if (parent_id == task.source_session_id and parent_run_for_child(request.run_id) == task.run_id
                and (not approval or request.payload.get('subagentSessionId') == str(session_id))):
            return request
    return None


def voice_start_pending(session_id):
    # A spoken task reserves its identity before Runtime.start commits its run.
    # After admission the normal run/parked-wait checks own serialization.
    return select(VoiceDelegation.id).where(
        VoiceDelegation.source_session_id == session_id,
        VoiceDelegation.active.is_(True), VoiceDelegation.run_id.is_(None),
        VoiceDelegation.status == "starting",
    ).exists()


async def active_session_task(db: AsyncSession, session: ChatSession | VoiceConnection, *, lock=False) -> VoiceDelegation | None:
    session_id = session.session_id if isinstance(session, VoiceConnection) else session.id
    query = select(VoiceDelegation).where(
        VoiceDelegation.source_session_id == session_id,
        VoiceDelegation.user_id == session.user_id,
        VoiceDelegation.active.is_(True),
    )
    run = select(AgentRun.id).where(AgentRun.id == VoiceDelegation.run_id, AgentRun.session_id == session_id,
                                    AgentRun.automation_origin.is_(False))
    if lock:
        running = run.where(AgentRun.status.in_(('running', 'waiting_input', 'waiting_approval')))
        return await db.scalar(query.where(running.exists()).with_for_update().execution_options(populate_existing=True))
    return await db.scalar(query.where(VoiceDelegation.run_id.is_(None) | run.exists()))


async def is_voice_run(db: AsyncSession, session: ChatSession, run_id: UUID) -> bool:
    task = await active_session_task(db, session)
    return task is not None and run_id == (task.run_id or uuid5(task.id, "run"))


async def active_connection(db: AsyncSession, session_id: UUID) -> VoiceConnection | None:
    return await active_connections(db, select(VoiceConnection.session_id).where(VoiceConnection.session_id == session_id))


async def active_connections(db: AsyncSession, session_ids: Select) -> VoiceConnection | None:
    return await db.scalar(select(VoiceConnection).where(
        VoiceConnection.session_id.in_(session_ids),
        VoiceConnection.status.in_(("starting", "active")),
        VoiceConnection.lease_until > datetime.now(UTC),
    ))

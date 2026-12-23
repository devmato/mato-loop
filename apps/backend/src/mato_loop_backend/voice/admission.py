from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    QuestionRequest,
    VoiceConnection,
    VoiceDelegation,
)


async def pending(db, task, model: type[ApprovalRequest] | type[QuestionRequest], *, request_id=None, exclude=None, lock=False):
    """Both interaction types belong to the origin session but may wait on a child run."""
    from mato_loop_backend.agent.subagents import parent_run_for_child

    if not task or not task.active or not task.run_id or not task.source_session_id:
        return None
    approval = model is ApprovalRequest
    query = select(model, AgentRun.session_id, ChatSession.parent_session_id).join(
        AgentRun, AgentRun.id == model.run_id,
    ).join(ChatSession, ChatSession.id == AgentRun.session_id).where(
        model.session_id == task.source_session_id, model.status == 'pending', ChatSession.user_id == task.user_id,
        AgentRun.status == ('waiting_approval' if approval else 'waiting_input'),
    ).order_by(model.created_at, model.id)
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

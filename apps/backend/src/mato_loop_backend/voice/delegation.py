from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid5

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    UserAccount,
    VoiceConnection,
    VoiceDelegation,
    VoiceOperation,
)
from mato_loop_backend.sessions import service
from mato_loop_backend.sessions.commands import parse_command
from mato_loop_backend.sessions.contracts import ContinueRunRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.voice.admission import active_session_task


async def current_run(db: AsyncSession, session_id: UUID) -> AgentRun | None:
    """Only an ordinary root can be observed, steered or stopped by voice."""
    runs = (await db.scalars(select(AgentRun).where(
        AgentRun.session_id == session_id, AgentRun.parent_run_id.is_(None), AgentRun.status.in_(service.ACTIVE_RUN_STATUSES),
        AgentRun.automation_origin.is_(False),
    ).limit(2).execution_options(populate_existing=True))).all()
    if len(runs) > 1:
        raise service.SessionServiceError(409, "session.runAlreadyActive")
    return runs[0] if runs else None


async def automation_active(db: AsyncSession, session_id: UUID) -> bool:
    return bool(await db.scalar(select(AgentRun.id).where(
        AgentRun.session_id == session_id, AgentRun.parent_run_id.is_(None),
        AgentRun.automation_origin.is_(True), AgentRun.status.in_(service.ACTIVE_RUN_STATUSES),
    ).limit(1)))


async def observe(db: AsyncSession, session: ChatSession) -> None:
    """Bind only the existing main run of the locked chat, without starting work."""
    run = await current_run(db, session.id)
    if run is None:
        return
    task = await active_session_task(db, session)
    if task:
        if task.run_id != run.id:
            raise service.SessionServiceError(409, "voice.busy")
        return
    db.add(VoiceDelegation(
        user_id=session.user_id, source_session_id=session.id,
        run_id=run.id, status=run.status,
    ))


async def submit(
    db: AsyncSession, connection: VoiceConnection, operation_id: UUID, text: str,
    *, revalidate: Callable[[AsyncSession], Awaitable[VoiceConnection]],
    expected_run: UUID | None,
    voice_context: list[dict[str, str]] | None = None,
) -> dict:
    source = await db.scalar(select(ChatSession).where(
        ChatSession.id == connection.session_id, ChatSession.user_id == connection.user_id,
    ).with_for_update())
    if source is None:
        raise service.SessionServiceError(404, "session.notFound")
    if blocked := await session_work_blocked(db, source):
        raise service.SessionServiceError(409, blocked)
    user = await db.get(UserAccount, source.user_id)
    if user is None or not user.is_active:
        raise service.SessionServiceError(401, "auth.notAuthenticated")
    task = await active_session_task(db, source)
    run = await current_run(db, source.id)
    if (run.id if run else None) != expected_run or (task and task.run_id != expected_run):
        return await _finish(db, operation_id, {"requiresUi": True})
    if not run and await automation_active(db, source.id):
        return await _finish(db, operation_id, {"error": {"code": "session.runAlreadyActive"}})
    if parse_command(text) is not None:
        return await _finish(db, operation_id, {"requiresUi": True})
    if run:
        if not task:
            return await _finish(db, operation_id, {"requiresUi": True})
        result = await service.continue_run(
            source.id, run.id, ContinueRunRequest(content=text, message_id=uuid5(operation_id, "voice")),
            user, db, attachments=None, voice=True, voice_context=voice_context,
            owned_session_query=service.get_owned_session, message_serializer=message_payload,
        )
        return await _finish(db, operation_id, {"runId": str(run.id), "requiresUi": bool(result.get("requiresUi"))})
    if task:
        return await _finish(db, operation_id, {"requiresUi": True})
    task = VoiceDelegation(
        id=uuid5(operation_id, "task"), user_id=source.user_id,
        source_session_id=source.id, run_id=None,
    )
    db.add(task)
    await db.flush()
    # Derive the run identity from the reservation so recovery never adopts an unrelated chat run.
    task_id = task.id
    run_id = uuid5(task_id, "run")
    await db.commit()
    try:
        await revalidate(db)
        run = await service.start_message(
            db, source, text, source.agent_profile_id,
            run_id=run_id, voice_connection_id=connection.id, voice_context=voice_context,
        )
    except (service.SessionServiceError, AgentRunError) as exc:
        await db.rollback()
        task = await db.scalar(select(VoiceDelegation).where(
            VoiceDelegation.id == task_id,
        ).with_for_update())
        if task is None or await db.get(AgentRun, run_id) is not None:
            raise
        task.active = False
        task.status = "failed"
        return await _finish(db, operation_id, {"error": {"code": exc.code}})
    task.run_id = run.id
    task.status = run.status
    return await _finish(db, operation_id, {"runId": str(run.id)})


async def _finish(db: AsyncSession, operation_id: UUID, result: dict) -> dict:
    operation = await db.get(VoiceOperation, operation_id)
    assert operation is not None
    operation.result = result
    await db.commit()
    return result


async def next_result(db: AsyncSession, live) -> VoiceDelegation | None:
    """Prefer the current request. A correction supersedes speech, not the written result."""
    return (await db.scalars(select(VoiceDelegation).execution_options(populate_existing=True).where(
        VoiceDelegation.source_session_id == live.session_id,
        VoiceDelegation.user_id == live.user_id, VoiceDelegation.active.is_(False),
        VoiceDelegation.announced.is_(False),
        VoiceDelegation.run_id.not_in(live.superseded),
        or_(VoiceDelegation.created_at >= live.connected_at,
            VoiceDelegation.run_id.in_(select(AgentRun.id).where(AgentRun.completed_at >= live.connected_at))),
        VoiceDelegation.result_message_id.is_not(None),
        VoiceDelegation.result_message_id.not_in(live.result_receipts.keys()),
    ).order_by((VoiceDelegation.run_id == live.current_request).desc(),
               VoiceDelegation.created_at.desc(), VoiceDelegation.id).limit(1))).first()


async def reconcile(
    db: AsyncSession, *, user_id: UUID | None = None, session_id: UUID | None = None,
    skip_sessions: set[UUID] | None = None, commit: bool = True,
) -> None:
    query = select(VoiceDelegation).where(VoiceDelegation.active.is_(True))
    if user_id is not None:
        query = query.where(VoiceDelegation.user_id == user_id)
    if session_id is not None:
        query = query.where(VoiceDelegation.source_session_id == session_id)
    if skip_sessions:
        source = VoiceDelegation.source_session_id
        query = query.where(source.is_(None) | source.not_in(skip_sessions))
    tasks = (await db.scalars(query.with_for_update(skip_locked=True))).all()
    for task in tasks:
        # A committed run may precede the final delegation update after interruption.
        run = await db.get(AgentRun, task.run_id or uuid5(task.id, "run")) if task.source_session_id else None
        if run and (run.session_id != task.source_session_id or run.automation_origin):
            run = None
        if run:
            task.run_id = run.id
            task.status = run.status
            if run.status in service.ACTIVE_RUN_STATUSES:
                continue
        if run is None and task.status == "starting":
            # Give an in-flight admission time to commit; unknown outcomes never replay.
            if (datetime.now(UTC) - task.created_at).total_seconds() < 90:
                continue
        task.active = False
        if run is None:
            task.status = "outcome_unknown"
        task.result_message_id = run.result_message_id if run else None
    if commit:
        await db.commit()
    else:
        await db.flush()

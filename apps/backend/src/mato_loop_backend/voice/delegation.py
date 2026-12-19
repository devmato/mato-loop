from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid5

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    Message,
    UserAccount,
    VoiceConnection,
    VoiceDelegation,
    VoiceOperation,
)
from mato_loop_backend.providers.adaptive_config import resolve_targets
from mato_loop_backend.sessions import service
from mato_loop_backend.sessions.contracts import ActiveFileContext
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.sessions.trust import handoff_model_binding
from mato_loop_backend.settings import apply_session_ai, load_effective_ai
from mato_loop_backend.settings.models import TrustLevel
from mato_loop_backend.voice.approvals import pending_voice_approval, voice_approval_allowed

ACTIVE = ("queued", "running", "waiting_approval", "waiting_input")


class VoiceFollowup(BaseModel):
    content: str
    message_id: UUID
    active_file: ActiveFileContext | None = None


def task_payload(
    task: VoiceDelegation,
    run: AgentRun | None,
    approval: ApprovalRequest | None = None,
    trust: TrustLevel = TrustLevel.PRIVATE,
) -> dict:
    waiting_approval = approval is not None or bool(run and run.status == "waiting_approval")
    return {
        "taskId": str(task.id), "sessionId": str(task.work_session_id) if task.work_session_id else None,
        "runId": str(task.run_id) if task.run_id else None,
        "status": "waiting_approval" if waiting_approval else run.status if run else task.status,
        "active": task.active and (run is None or run.status in ACTIVE),
        "requiresUi": bool(run and run.status == "waiting_input")
        or (waiting_approval and approval is None),
        **({
            "approvalId": str(approval.id),
            "approvalVoiceAllowed": voice_approval_allowed(approval, trust),
        } if waiting_approval and approval is not None else {}),
    }


async def tasks_for(
    db: AsyncSession,
    session: ChatSession,
    *,
    trust: TrustLevel = TrustLevel.PRIVATE,
    spoken_approval_id: UUID | None = None,
) -> list[dict]:
    tasks = await db.execute(select(VoiceDelegation, AgentRun).outerjoin(
        AgentRun, AgentRun.id == VoiceDelegation.run_id,
    ).where(
        VoiceDelegation.user_id == session.user_id,
        VoiceDelegation.source_session_id == session.id,
    ).order_by(VoiceDelegation.created_at.desc()).limit(10))
    payloads = []
    for task, run in tasks:
        approval = None
        if task.active and run and run.status in ACTIVE:
            approval = await pending_voice_approval(db, task, approval_id=spoken_approval_id)
        payload = task_payload(task, run, approval, trust)
        if approval is not None:
            payload["approvalVoiceAllowed"] &= approval.id == spoken_approval_id
            payload["requiresUi"] = not payload["approvalVoiceAllowed"]
        payloads.append(payload)
    return payloads


async def submit(
    db: AsyncSession, connection: VoiceConnection, call_id: str, text: str,
    *, revalidate: Callable[[AsyncSession], Awaitable[VoiceConnection]],
    voice_model_id: UUID | None = None, voice_protection: bool = False,
) -> dict:
    source = await db.scalar(select(ChatSession).where(
        ChatSession.id == connection.session_id, ChatSession.user_id == connection.user_id,
    ).with_for_update())
    if source is None:
        raise service.SessionServiceError(404, "session.notFound")
    previous = await db.scalar(select(VoiceOperation).where(
        VoiceOperation.connection_id == connection.id, VoiceOperation.provider_call_id == call_id,
    ))
    if previous:
        return previous.result or {"error": {"code": "voice.taskOutcomeUnknown"}}
    if blocked := await session_work_blocked(db, source):
        raise service.SessionServiceError(409, blocked)
    user = await db.get(UserAccount, source.user_id)
    if user is None or not user.is_active:
        raise service.SessionServiceError(401, "auth.notAuthenticated")
    operation = VoiceOperation(connection_id=connection.id, provider_call_id=call_id, name="turn")
    db.add(operation)
    await db.flush()
    operation_id = operation.id
    task = await db.scalar(select(VoiceDelegation).where(
        VoiceDelegation.user_id == source.user_id, VoiceDelegation.source_session_id == source.id,
        VoiceDelegation.work_session_id == source.id, VoiceDelegation.active.is_(True),
    ))
    if task:
        run = await db.get(AgentRun, task.run_id) if task.run_id else None
        if not run or run.session_id != source.id or run.status not in ACTIVE:
            return await _finish(db, operation_id, {"requiresUi": True})
        # Interrupting playback alone must never cancel work.
        if text.casefold().strip(" .!?") in {"stopp den auftrag", "stoppe den auftrag", "auftrag abbrechen"}:
            run_id = run.id
            await db.commit()
            await revalidate(db)
            await db.commit()
            await AgentRuntime.cancel_and_wait(run_id)
            return await _finish(db, operation_id, {"status": "stop_requested"})
        anchor = await db.get(Message, run.input_message_id) if run.input_message_id else None
        host = (anchor.provider_data or {}).get("_matoloop", {}) if anchor else {}
        model_id = voice_model_id
        if model_id is None:
            ai = apply_session_ai(await load_effective_ai(db, source.user_id), source)
            if ai._model_selection_required:
                raise service.SessionServiceError(409, "session.modelSelectionRequired")
            model_id = ai.default_model_id
            # Adaptive changes the run's target, not the session's selection.
            if route := host.get("adaptive"):
                model = service.model_for_session(ai, model_id)
                provider = service.provider_for_session(ai, model)
                if (not provider or provider.adapter_type != "adaptive" or route.get("virtualId") != str(model_id)
                        or host.get("adaptiveBinding") != handoff_model_binding(model, provider)
                        or route.get("targetId") != str(run.model_config_id)):
                    return await _finish(db, operation_id, {"requiresUi": True})
                try:
                    model_id = resolve_targets(ai, provider, model)[route["tier"]][0].id
                except (KeyError, ValueError):
                    return await _finish(db, operation_id, {"requiresUi": True})
        if (run.model_config_id != model_id or run.agent_profile_id != source.agent_profile_id
                or host.get("voiceProtection") != voice_protection or host.get("voice") is not True):
            return await _finish(db, operation_id, {"requiresUi": True})
        result = await service.continue_run(
            source.id, run.id, VoiceFollowup(content=text, message_id=uuid5(operation_id, "voice")),
            user, db, attachments=None, voice=True,
            owned_session_query=service.get_owned_session, message_serializer=message_payload,
        )
        return await _finish(db, operation_id, {**task_payload(task, run), "requiresUi": bool(result.get("requiresUi"))})
    task = VoiceDelegation(
        id=uuid5(operation_id, "task"), user_id=source.user_id,
        source_session_id=source.id, work_session_id=source.id, run_id=None,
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
            run_id=run_id, voice_connection_id=connection.id,
            model_id_override=voice_model_id, voice_protection=voice_protection,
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
    return await _finish(db, operation_id, task_payload(task, run))


async def _finish(db: AsyncSession, operation_id: UUID, result: dict) -> dict:
    operation = await db.get(VoiceOperation, operation_id)
    assert operation is not None
    operation.result = result
    await db.commit()
    return result


async def reconcile(
    db: AsyncSession, *, user_id: UUID | None = None, session_id: UUID | None = None,
) -> None:
    query = select(VoiceDelegation).where(VoiceDelegation.active.is_(True))
    if user_id is not None:
        query = query.where(VoiceDelegation.user_id == user_id)
    if session_id is not None:
        query = query.where(VoiceDelegation.source_session_id == session_id)
    tasks = (await db.scalars(query.with_for_update(skip_locked=True))).all()
    for task in tasks:
        run = await db.get(AgentRun, task.run_id) if task.run_id else None
        if run and run.status in ACTIVE:
            task.status = run.status
            continue
        # A committed run may precede the final delegation update after interruption.
        if run is None and task.source_session_id:
            run = await db.get(AgentRun, uuid5(task.id, "run"))
            if run:
                task.run_id = run.id
                task.status = run.status
                if run.status in ACTIVE:
                    continue
        if run is None and task.status == "starting":
            # Give an in-flight admission time to commit; unknown outcomes never replay.
            if (datetime.now(UTC) - task.created_at).total_seconds() < 90:
                continue
        task.active = False
        task.status = run.status if run else "outcome_unknown"
        result = await db.get(Message, run.result_message_id) if run and run.result_message_id else None
        task.result_message_id = result.id if result else None
    await db.commit()

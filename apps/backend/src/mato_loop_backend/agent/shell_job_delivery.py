"""Deliver queued shell completions as evidence, not as user input."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.execution.shell_jobs import model_output
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ExecutionAgent,
    Message,
    QueuedMessage,
    ShellJob,
)
from mato_loop_backend.sessions.message_queue import SHELL_RESULT
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.voice.admission import active_connection, active_session_task


def is_shell_continuation(run: AgentRun, anchor: Message | None) -> bool:
    host = (anchor.provider_data or {}).get("_matoloop", {}) if anchor is not None else {}
    return (host.get("origin") == "host" and not host.get("shellJobRoundUpdate") and host.get("runId") == str(run.id)
            and host.get("shellJobSessionId") == str(run.session_id))


async def has_pending_shell_result(db: AsyncSession, run: AgentRun, records: list[Message]) -> bool:
    call_ids = []
    for record in records:
        if record.role != "tool" or record.trust_level != run.trust_level or record.tool_call_id is None:
            continue
        host = (record.provider_data or {}).get("_matoloop", {})
        execution = host.get("shellExecution", {})
        if (host.get("runId") == str(run.id) and host.get("toolName") == "shell_run"
                and execution.get("id") and execution.get("currentDirectory") == run.current_directory_snapshot):
            call_ids.append(record.tool_call_id)
    # A command that just finished still counts until its queued result is delivered.
    return bool(call_ids and await db.scalar(select(select(ShellJob.id).where(
        ShellJob.session_id == run.session_id, ShellJob.run_id == run.id,
        ShellJob.execution_agent_id == run.execution_agent_id, ShellJob.tool_call_id.in_(call_ids),
        ShellJob.delivered_at.is_(None), ShellJob.suppress_wakeup.is_(False),
    ).exists())))


@dataclass(slots=True)
class ShellCompletion:
    entry: QueuedMessage
    job: ShellJob
    trust_level: str
    directory: str | None
    agent_revision: int | None
    request_id: UUID | None

    @property
    def binding(self) -> tuple[UUID, int | None, str | None, str]:
        return self.job.execution_agent_id, self.agent_revision, self.directory, self.trust_level

    def payload(self, delivered_at: datetime) -> dict:
        job = self.job
        job.delivered_at = delivered_at
        return {
            "id": str(job.id), "runId": str(job.run_id), "toolCallId": job.tool_call_id,
            "status": job.status, "exitCode": job.exit_code,
            "output": model_output(job.output, failed=job.status != "completed"),
        }


def _run_binding(run: AgentRun) -> tuple[UUID | None, int | None, str | None, str]:
    return run.execution_agent_id, run.execution_agent_revision, run.current_directory_snapshot, run.trust_level


def _message(run: AgentRun, session: ChatSession, results: list[ShellCompletion], *, inline: bool = False) -> Message:
    now = datetime.now(UTC)
    return Message(
        session_id=session.id, role="assistant", trust_level=run.trust_level,
        content="", created_at=now, attachments=[],
        provider_data={"_matoloop": {
            "origin": "host", "runId": str(run.id),
            "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
            "shellJobSessionId": str(session.id),
            "continuationSegment": True, "shellJobResults": [result.payload(now) for result in results],
            **({"shellJobRoundUpdate": True} if inline else {
                "shellRequestId": str(results[0].request_id) if results[0].request_id else None,
            }),
        }},
    )


@dataclass(slots=True)
class ShellContinuation:
    results: list[ShellCompletion]

    def validate_workspace(self, run: AgentRun) -> None:
        if _run_binding(run) != self.results[0].binding:
            raise AgentRunError("session.queueContextChanged")

    def message(self, run: AgentRun, session: ChatSession) -> Message:
        self.validate_workspace(run)
        if session.trust_level == TrustLevel.PUBLIC.value and run.trust_level != TrustLevel.PUBLIC.value:
            raise AgentRunError("session.queueContextChanged")
        return _message(run, session, self.results)


async def _validate_command(db: AsyncSession, session: ChatSession, request: Message | None) -> None:
    from mato_loop_backend.sessions.command_contracts import command_context
    from mato_loop_backend.sessions.commands import parse_command, prepare_command
    from mato_loop_backend.sessions.git_commands import validate_git_context
    from mato_loop_backend.sessions.service import SessionServiceError

    saved = command_context((request.provider_data or {}).get("_matoloop", {}).get("codingCommand", {})) if request else {}
    if saved.get("commandSource") != "git":
        return
    command = parse_command(request.content)
    if command is None:
        raise AgentRunError("session.queueContextChanged")
    try:
        # Resolve the current binding without submitting another user message or running the workflow again.
        current = await prepare_command(db, session, command, request.content)
        validate_git_context(saved, command_context(current))
    except SessionServiceError as exc:
        raise AgentRunError(exc.code, params=exc.params) from exc


def _entries(session_id: UUID):
    return select(QueuedMessage).where(
        QueuedMessage.session_id == session_id, QueuedMessage.payload.has_key(SHELL_RESULT),
    ).order_by(QueuedMessage.position)


async def _completion(
    db: AsyncSession, session: ChatSession, entry: QueuedMessage, *, active_run: AgentRun | None = None,
) -> ShellCompletion | None:
    job = await db.get(ShellJob, UUID(entry.payload[SHELL_RESULT]), with_for_update=True)
    if (job is None or job.session_id != session.id or job.completed_at is None
            or job.delivered_at is not None or job.suppress_wakeup
            or job.execution_agent_id != session.preferred_execution_agent_id):
        return None
    origin = await db.get(AgentRun, job.run_id)
    if (origin is None or origin.session_id != session.id or origin.parent_run_id is not None or origin.automation_origin
            or (origin.status != "completed" and not (active_run is not None and origin.id == active_run.id))):
        return None
    metadata = Message.provider_data["_matoloop"]
    result = await db.scalar(select(Message).where(
        Message.session_id == session.id, Message.role == "tool", Message.tool_call_id == job.tool_call_id,
        metadata["runId"].as_string() == str(job.run_id), metadata["toolName"].as_string() == "shell_run",
        metadata["shellExecution"]["id"].as_string() == str(job.id),
    ))
    if result is None:
        return None
    directory = result.provider_data["_matoloop"]["shellExecution"].get("currentDirectory")
    anchor = await db.get(Message, origin.input_message_id) if origin.input_message_id else None
    if is_shell_continuation(origin, anchor):
        request_id = anchor.provider_data["_matoloop"].get("shellRequestId")
        anchor = await db.get(Message, UUID(request_id)) if request_id else None
    request = anchor if anchor and anchor.role == "user" and anchor.session_id == session.id else None
    await _validate_command(db, session, request)
    return ShellCompletion(entry, job, result.trust_level, directory, origin.execution_agent_revision,
                           request.id if request else None)


async def _compatible_results(db, session, entries, binding, *, active_run=None) -> list[ShellCompletion]:
    results = []
    job_ids = set()
    for entry in entries:
        if entry.paused:
            continue
        try:
            result = await _completion(db, session, entry, active_run=active_run)
        except AgentRunError:
            continue
        if result is not None and result.binding == binding:
            await db.delete(entry)
            if result.job.id not in job_ids:
                results.append(result)
                job_ids.add(result.job.id)
    return results


async def deliver_round(db: AsyncSession, session: ChatSession, run: AgentRun) -> None:
    """Append one batch to a running chat at a model boundary."""
    from mato_loop_backend.agent.runtime import AgentRuntime

    if session.session_type != "chat" or session.parent_session_id is not None or run.automation_origin:
        return
    if run.execution_agent_id is None or not await db.scalar(select(_entries(session.id).exists())):
        return
    await AgentRuntime._ensure_user_active(db, session.user_id, for_update=True)
    if await db.scalar(select(ChatSession.id).where(ChatSession.id == session.id).with_for_update()) is None:
        return
    await db.refresh(session)
    if ((session.trust_level == TrustLevel.PUBLIC.value and run.trust_level != TrustLevel.PUBLIC.value)
            or await session_work_blocked(db, session)
            or await active_connection(db, session.id) or await active_session_task(db, session)):
        await db.commit()
        return
    agent_revision = await db.scalar(select(ExecutionAgent.revision).where(
        ExecutionAgent.id == run.execution_agent_id, ExecutionAgent.user_id == session.user_id,
        ExecutionAgent.revoked_at.is_(None),
    ))
    if agent_revision is not None and agent_revision == run.execution_agent_revision:
        results = await _compatible_results(db, session, (await db.scalars(_entries(session.id))).all(),
                                            _run_binding(run), active_run=run)
        if results:
            db.add(_message(run, session, results, inline=True))
    await db.commit()


async def admit(db: AsyncSession, session: ChatSession, entry: QueuedMessage) -> None:
    from mato_loop_backend.agent.runtime import AgentRuntime

    if await active_connection(db, session.id) or await active_session_task(db, session):
        return
    entry_id = entry.id
    try:
        first = None
        if session.parent_session_id is None and session.session_type == "chat" and not await session_work_blocked(db, session):
            first = await _completion(db, session, entry)
        if first is None:
            await db.delete(entry)
            await db.commit()
            return
        entries = (await db.scalars(_entries(session.id).where(QueuedMessage.id != entry_id))).all()
        results = await _compatible_results(db, session, entries, first.binding)
        await db.delete(entry)
        batch = [first, *(result for result in results if result.job.id != first.job.id)]
        await AgentRuntime.start(db, session, "", run_id=entry_id, shell_continuation=ShellContinuation(batch))
    except AgentRunError as exc:
        # Rolling back restores the queue entry. A transient active run/voice task can retry;
        # other admission failures leave the result in the tool view, not at the head of the queue.
        await db.rollback()
        if exc.code not in {"session.runAlreadyActive", "voice.busy"}:
            if pending := await db.get(QueuedMessage, entry_id):
                await db.delete(pending)
                await db.commit()

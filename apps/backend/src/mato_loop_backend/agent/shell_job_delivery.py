"""Admit a queued shell completion as evidence, not as user input."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.execution.shell_jobs import model_output
from mato_loop_backend.models import AgentRun, ChatSession, Message, QueuedMessage, ShellJob
from mato_loop_backend.sessions.message_queue import SHELL_RESULT
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.voice.admission import active_connection, active_session_task


def is_shell_continuation(run: AgentRun, anchor: Message | None) -> bool:
    host = (anchor.provider_data or {}).get("_matoloop", {}) if anchor is not None else {}
    return (host.get("origin") == "host" and host.get("runId") == str(run.id)
            and host.get("shellJobSessionId") == str(run.session_id))


@dataclass(slots=True)
class ShellContinuation:
    job: ShellJob
    trust_level: str
    directory: str | None
    agent_revision: int | None
    request_id: UUID | None

    def validate_workspace(self, run: AgentRun) -> None:
        if (run.execution_agent_id != self.job.execution_agent_id
                or run.execution_agent_revision != self.agent_revision
                or run.current_directory_snapshot != self.directory):
            raise AgentRunError("session.queueContextChanged")

    def message(self, run: AgentRun, session: ChatSession) -> Message:
        self.validate_workspace(run)
        if self.trust_level != run.trust_level or (
            session.trust_level == TrustLevel.PUBLIC.value and run.trust_level != TrustLevel.PUBLIC.value
        ):
            raise AgentRunError("session.queueContextChanged")
        job = self.job
        now = datetime.now(UTC)
        job.delivered_at = now
        return Message(
            session_id=session.id, role="assistant", trust_level=run.trust_level,
            content="Ein Hintergrundprozess wurde abgeschlossen.", created_at=now, attachments=[],
            provider_data={"_matoloop": {
                "origin": "host", "runId": str(run.id),
                "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
                "shellJobSessionId": str(session.id),
                "shellRequestId": str(self.request_id) if self.request_id else None,
                "continuationSegment": True, "shellJobResults": [{
                    "id": str(job.id), "runId": str(job.run_id), "toolCallId": job.tool_call_id,
                    "status": job.status, "exitCode": job.exit_code,
                    "output": model_output(job.output),
                }],
            }},
        )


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


async def admit(db: AsyncSession, session: ChatSession, entry: QueuedMessage) -> None:
    from mato_loop_backend.agent.runtime import AgentRuntime

    if await active_connection(db, session.id) or await active_session_task(db, session):
        return
    job = await db.get(ShellJob, UUID(entry.payload[SHELL_RESULT]), with_for_update=True)
    if (job is None or job.session_id != session.id or job.completed_at is None
            or job.delivered_at is not None or job.suppress_wakeup
            or session.parent_session_id is not None or session.session_type != "chat"
            or await session_work_blocked(db, session)):
        await db.delete(entry)
        await db.commit()
        return
    origin = await db.get(AgentRun, job.run_id)
    metadata = Message.provider_data["_matoloop"]
    result = await db.scalar(select(Message).where(
        Message.session_id == session.id, Message.role == "tool", Message.tool_call_id == job.tool_call_id,
        metadata["runId"].as_string() == str(job.run_id), metadata["toolName"].as_string() == "shell_run",
        metadata["shellExecution"]["id"].as_string() == str(job.id),
    ))
    entry_id = entry.id
    await db.delete(entry)
    if (origin is None or origin.session_id != session.id or origin.status != "completed"
            or origin.parent_run_id is not None or origin.automation_origin or result is None
            or job.execution_agent_id != session.preferred_execution_agent_id):
        await db.commit()
        return
    try:
        anchor = await db.get(Message, origin.input_message_id) if origin.input_message_id else None
        if is_shell_continuation(origin, anchor):
            request_id = anchor.provider_data["_matoloop"].get("shellRequestId")
            anchor = await db.get(Message, UUID(request_id)) if request_id else None
        request = anchor if anchor and anchor.role == "user" and anchor.session_id == session.id else None
        await _validate_command(db, session, request)
        directory = result.provider_data["_matoloop"]["shellExecution"].get("currentDirectory")
        await AgentRuntime.start(db, session, "", run_id=entry_id, shell_continuation=ShellContinuation(
            job, result.trust_level, directory, origin.execution_agent_revision, request.id if request else None,
        ))
    except AgentRunError as exc:
        # Rolling back restores the queue entry. A transient active run/voice task can retry;
        # other admission failures leave the result in the tool view, not at the head of the queue.
        await db.rollback()
        if exc.code not in {"session.runAlreadyActive", "voice.busy"}:
            if pending := await db.get(QueuedMessage, entry_id):
                await db.delete(pending)
                await db.commit()

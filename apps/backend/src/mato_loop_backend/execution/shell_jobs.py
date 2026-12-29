"""Keep the existing remote shell request alive independently of its waiting run."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID
from weakref import WeakValueDictionary

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.change_events import change_events
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution.client import ExecutionClientError
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.execution.paths import within
from mato_loop_backend.models import ChatSession, ShellJob, UserAccount
from mato_loop_backend.tools.process_output import redact_process_output

logger = logging.getLogger(__name__)
ACTIVE = ("running", "stopping")
BackgroundSource = Literal["user", "auto", "agent"]
CommandKey = tuple[str, str, bytes]

# The model round owns the listener. Never retain a run (or output) for a detached job.
_deliveries: WeakValueDictionary[tuple[UUID, UUID], asyncio.Future[None]] = WeakValueDictionary()


def next_delivery(session_id: UUID, agent_id: UUID) -> asyncio.Future[None]:
    key = session_id, agent_id
    if (signal := _deliveries.get(key)) is None:
        _deliveries[key] = signal = asyncio.get_running_loop().create_future()
    return signal


def model_output(output: dict, *, failed: bool = False, delivery: bool = False) -> dict:
    redacted = redact_process_output({
        key: text if isinstance(text := output.get(key), str) else "" for key in ("stdout", "stderr")
    })
    marker = "\n[Middle omitted by host]\n"
    limit = 2000 if delivery and not failed else 4000
    head = limit // 4
    preview = {
        key: text[:head] + marker + text[-(limit - head - len(marker)):] if len(text) > limit else text
        for key, text in redacted.items()
    }
    return {
        **preview, "truncated": bool(output.get("truncated")) or preview != redacted,
        **({"noMatches": True} if output.get("noMatches") is True else {}),
    }


def stage_delivery(db: AsyncSession, job_id: UUID, session_id: UUID) -> None:
    from mato_loop_backend.models import QueuedMessage
    from mato_loop_backend.sessions.message_queue import SHELL_RESULT

    db.add(QueuedMessage(session_id=session_id, payload={SHELL_RESULT: str(job_id)}))


def job_payload(job: ShellJob, *, background: bool = True, controllable: bool = False) -> dict:
    actions = []
    if controllable and job.status == "running":
        actions.append("stop" if background else "background")
    return {
        "id": str(job.id), "runId": str(job.run_id), "toolCallId": job.tool_call_id,
        "command": job.command, "status": job.status, "background": background,
        "startedAt": job.started_at.isoformat(), "exitCode": job.exit_code,
        "completedAt": job.completed_at.isoformat() if job.completed_at else None,
        "actions": actions,
    }


@dataclass(slots=True)
class LiveShellJob:
    row: ShellJob
    user_id: UUID
    command_key: CommandKey | None = field(default=None, repr=False)
    background_source: BackgroundSource | None = None
    task: asyncio.Task | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    detached: asyncio.Event = field(default_factory=asyncio.Event)
    detaching: bool = False
    process_done: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def summary(self) -> dict:
        return job_payload(self.row, background=self.detached.is_set(), controllable=self.ready.is_set())

    def signal(self) -> None:
        self.changed.set()
        self.changed = asyncio.Event()

    def publish(self) -> None:
        self.signal()
        change_events.publish(self.user_id, {("shell_jobs", self.row.session_id)})

    async def background(self, source: BackgroundSource) -> dict:
        from mato_loop_backend.sessions.state import session_work_blocked

        if self.detached.is_set() or self.row.status != "running" or not self.ready.is_set():
            return self.summary()
        row = self.row
        async with AsyncSessionFactory() as db:
            # Take database locks before the live lock; teardown stops jobs with the session locked.
            owner = await db.scalar(select(UserAccount.id).where(
                UserAccount.id == self.user_id, UserAccount.is_active.is_(True),
            ).with_for_update(read=True))
            if owner is None:
                return self.summary()
            session = await db.scalar(select(ChatSession).where(
                ChatSession.user_id == self.user_id, ChatSession.id == row.session_id,
            ).with_for_update(read=True, key_share=True))
            if session is None or await session_work_blocked(db, session):
                return self.summary()
            async with self.lock:
                if self.detached.is_set() or row.status != "running":
                    return self.summary()
                # Copy the redacted snapshot; callbacks keep updating the in-memory copy.
                db.add(ShellJob(
                    id=row.id, session_id=row.session_id, run_id=row.run_id,
                    tool_call_id=row.tool_call_id, execution_agent_id=row.execution_agent_id,
                    started_at=row.started_at, command=row.command, status=row.status, output=dict(row.output),
                ))
                commit = asyncio.create_task(db.commit())
                # The DB may release its locks before the awaiting coroutine resumes.
                self.detaching = True
                cancelled = False
                try:
                    try:
                        await asyncio.shield(commit)
                    except asyncio.CancelledError:
                        await commit
                        cancelled = True
                    self.background_source = source
                    self.detached.set()
                finally:
                    self.detaching = False
                self.publish()
                if cancelled:
                    raise asyncio.CancelledError
                return self.summary()

    async def stop(self, *, suppress_wakeup: bool = False) -> dict:
        async with self.lock:
            if suppress_wakeup:
                self.row.suppress_wakeup = True
            if self.row.status == "running" and self.detached.is_set():
                try:
                    async with asyncio.timeout(3):
                        sent = await execution_agent_connections.cancel(self.row.execution_agent_id, self.row.id)
                except TimeoutError:
                    sent = False
                if sent:
                    self.row.status = "stopping"
                    self.publish()
            return self.summary()

    def set_output(self, output: dict[str, Any]) -> None:
        # PostgreSQL JSONB rejects NUL even in an escaped string.
        self.row.output = {key: value.replace("\x00", "") if isinstance(value, str) else value
                           for key, value in output.items()}
        self.signal()

    async def finish(self, status: str, exit_code: int | None = None) -> None:
        async with self.lock:
            self.row.status = status
            self.row.exit_code = exit_code
            self.row.completed_at = datetime.now(UTC)
            # Teardown can wait for the remote request without waiting on its own DB locks.
            self.process_done.set()
        queued = False
        if self.detached.is_set():
            async with AsyncSessionFactory() as db:
                # Lock the parent before the job, matching trash/delete and queue admission.
                session = await db.scalar(select(ChatSession.id).where(
                    ChatSession.user_id == self.user_id, ChatSession.id == self.row.session_id,
                ).with_for_update(read=True, key_share=True))
                if session is not None:
                    saved = await db.scalar(update(ShellJob).where(
                        ShellJob.id == self.row.id, ShellJob.status.in_(ACTIVE),
                    ).values(
                        status=status, exit_code=exit_code, completed_at=self.row.completed_at,
                        output=self.row.output,
                        **({"suppress_wakeup": True} if self.row.suppress_wakeup else {}),
                    ).returning(ShellJob))
                    if saved is not None and not saved.suppress_wakeup:
                        stage_delivery(db, saved.id, saved.session_id)
                        queued = True
                    await db.commit()
        self.publish()
        if queued:
            from mato_loop_backend.sessions.message_queue import schedule_delivery

            if signal := _deliveries.pop((self.row.session_id, self.row.execution_agent_id), None):
                signal.set_result(None)
            schedule_delivery(self.row.session_id)


_live: dict[UUID, LiveShellJob] = {}


def live_job(session_id: UUID, job_id: UUID) -> LiveShellJob | None:
    job = _live.get(job_id)
    return job if job is not None and job.row.session_id == session_id else None


def matching_background_job(
    session_id: UUID, run_id: UUID, agent_id: UUID, command_key: CommandKey,
) -> LiveShellJob | None:
    return next((job for job in _live.values()
                 if job.detached.is_set() and job.row.status in ACTIVE and job.row.session_id == session_id
                 and job.row.run_id == run_id and job.row.execution_agent_id == agent_id
                 and job.command_key == command_key), None)


async def recent_jobs(db: AsyncSession, session_id: UUID) -> list[ShellJob]:
    return list((await db.scalars(select(ShellJob).where(ShellJob.session_id == session_id)
        .order_by(ShellJob.started_at.desc(), ShellJob.id.desc()).limit(50))).all()
    )


async def list_jobs(db: AsyncSession, session_id: UUID) -> list[dict]:
    jobs = {row.id: job_payload(row) for row in await recent_jobs(db, session_id)}
    jobs.update((job.row.id, job.summary()) for job in _live.values()
                if job.row.session_id == session_id and job.ready.is_set() and job.row.status in ACTIVE)
    return list(jobs.values())


async def stop_run(session_id: UUID, run_id: UUID) -> None:
    for job in tuple(_live.values()):
        if job.row.run_id == run_id and job.row.session_id == session_id and job.detached.is_set():
            await job.stop(suppress_wakeup=True)
    # Already finished jobs are ignored by queue admission once their origin run is cancelled.


def uses_worktree(user_id: UUID, agent_id: UUID | None, directory: str) -> bool:
    return any(
        job.user_id == user_id and job.row.execution_agent_id == agent_id
        and (job.detaching or job.detached.is_set()) and job.row.status in ACTIVE and job.command_key is not None
        and (within(job.command_key[0], directory) or within(directory, job.command_key[0]))
        for job in _live.values()
    )


async def stop_scope(user_id: UUID, session_ids: Collection[UUID] | None = None) -> bool:
    """Stop owned detached jobs, waiting briefly for the Agent's final response."""
    jobs = [job for job in _live.values() if job.user_id == user_id and (job.detaching or job.detached.is_set())
            and job.row.status in ACTIVE and (session_ids is None or job.row.session_id in session_ids)]
    for job in jobs:
        job.row.suppress_wakeup = True

    async def stop_one(job: LiveShellJob) -> bool:
        await job.stop()
        if job.row.status == "running":
            await job.stop()  # A failed send must not leave the job in a non-retryable state.
        await job.process_done.wait()
        return job.row.status != "unknown"

    try:
        async with asyncio.timeout(8):
            return all(await asyncio.gather(*(stop_one(job) for job in jobs)))
    except TimeoutError:
        return False


async def suppress_wakeups(db: AsyncSession, user_id: UUID, session_ids: Collection[UUID] | None = None) -> None:
    owned = select(ChatSession.id).where(ChatSession.user_id == user_id)
    if session_ids is not None:
        owned = owned.where(ChatSession.id.in_(session_ids))
    await db.execute(update(ShellJob).where(
        ShellJob.session_id.in_(owned), ShellJob.delivered_at.is_(None), ~ShellJob.suppress_wakeup,
    ).values(suppress_wakeup=True))


async def recover(db: AsyncSession) -> None:
    recovered = (await db.scalars(update(ShellJob).where(ShellJob.status.in_(ACTIVE)).values(
        status="unknown", completed_at=datetime.now(UTC),
    ).returning(ShellJob))).all()
    for job in recovered:
        if not job.suppress_wakeup:
            stage_delivery(db, job.id, job.session_id)


async def shutdown() -> None:
    tasks = [job.task for job in tuple(_live.values()) if job.task is not None and not job.task.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def register(job: LiveShellJob, task: asyncio.Task) -> None:
    _live[job.row.id] = job
    job.task = task

    def remove(finished: asyncio.Task) -> None:
        _live.pop(job.row.id, None)
        if not finished.cancelled():
            # Foreground callers receive the original exception; a detached failure is a job status.
            error = finished.exception()
            if error is not None and not isinstance(error, ExecutionClientError):
                logger.error("Shell request failed (%s)", type(error).__name__)

    task.add_done_callback(remove)

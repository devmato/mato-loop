"""Short-lived Explorer jobs. No browser session, database connection or file is held between entries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.workspace_service import (
    _agent_context,
    _FileContext,
    _join_path,
    _normalize_agent_path,
    _prepare_mutation,
    _require_agent_operations,
    _write_destination,
)
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution import (
    EventMessage,
    ExecutionAgentError,
    ExecutionClient,
    ExecutionClientError,
    TransferError,
    TransferGrant,
    WorkspaceExportResult,
    WorkspacePathResult,
    WorkspaceWriteResult,
    execution_agent_connections,
)
from mato_loop_backend.execution.paths import absolute_path, parent, windows_path, within
from mato_loop_backend.execution.relay import relays
from mato_loop_backend.files.computer import ComputerStorage
from mato_loop_backend.models import UserAccount
from mato_loop_backend.settings import InstanceLimits, SettingsStore

logger = logging.getLogger(__name__)


class CopyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_agent_id: UUID
    destination_agent_id: UUID
    folder: str = Field(min_length=1, max_length=4096)
    paths: list[Annotated[str, Field(min_length=1, max_length=4096)]] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_paths(self) -> CopyRequest:
        absolute_path(self.folder)
        for path in self.paths:
            if absolute_path(path).endswith("/") or (
                self.source_agent_id == self.destination_agent_id and within(self.folder, path)
            ):
                raise ValueError("Invalid copy source or destination")
        if len(set(self.paths)) != len(self.paths):
            raise ValueError("Duplicate copy source")
        return self


class CopyStatus(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
    id: UUID = Field(default_factory=uuid4)
    source_agent_id: UUID
    destination_agent_id: UUID
    folder: str
    count: int
    name: str
    index: int = 1
    status: Literal["running", "cancelling", "cancelled", "failed", "completed"] = "running"
    bytes: int = 0
    total: int | None = None
    completed: list[str] = Field(default_factory=list)
    error: str | None = None


class _Progress(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    bytes: int = Field(ge=0)
    total: int = Field(ge=0)


def _transfer(agent_id: UUID, grant: TransferGrant) -> dict:
    return {"url": execution_agent_connections.transfer_url(agent_id, grant.ticket_id), "token": grant.token}


async def _stream(
    source: ExecutionClient, destination: ExecutionClient, path: str, target: str, size: int,
    progress: Callable[[EventMessage], None],
) -> None:
    # The source supplies the digest in its authenticated PUT headers, before sending the body.
    with relays.open(source.agent_id, destination.agent_id, size) as relay:
        async def send() -> None:
            result = await source.request(
                "filesystem.export.stream", {"path": path, "transfer": _transfer(source.agent_id, relay.upload)},
                WorkspaceExportResult,
            )
            # A response without a PUT must not leave the receiver waiting for headers forever.
            if not relay.validated or result.size != size or result.sha256 != await relay.digest():
                raise ExecutionClientError("transfer.invalidContent")

        async def receive() -> None:
            digest = await relay.digest()
            written = await destination.request(
                "filesystem.import.stream",
                {"path": target, "transfer": _transfer(destination.agent_id, relay.download),
                 "size": size, "sha256": digest, "overwrite": False},
                WorkspaceWriteResult, on_event=progress,
            )
            if not relay.delivered or written.path != target or written.size != size or written.sha256 != digest:
                raise ExecutionClientError("transfer.invalidContent")

        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(send())
                receiver = group.create_task(receive())
        except asyncio.CancelledError:
            # Cancellation raced with the destination's atomic publish. Its verified result wins.
            if receiver.cancelled():
                raise
            receiver.result()
        except ExceptionGroup as errors:
            # Never turn an ambiguous outcome into a retryable name conflict.
            if len(errors.exceptions) == 1:
                error = errors.exceptions[0]
                if getattr(error, "code", None) != "file.pathAlreadyExists" or (
                    not receiver.cancelled() and receiver.exception() is error
                ):
                    raise error from None
            raise ExecutionClientError("executionAgent.outcomeUnknown") from errors


async def _listing(storage: ComputerStorage, folder: str) -> dict | None:
    # A directory listing is an optimization, not a prerequisite for copying an exact path.
    if not storage.client.supports("filesystem.list"):
        return None
    try:
        page = await storage.list(folder)
    except ExecutionClientError as exc:
        if exc.code not in {"file.accessDenied", "file.operationTooLarge", "file.invalidPath", "executionAgent.responseTooLarge"}:
            raise
        return None
    return page


@dataclass(slots=True)
class _Job:
    owner: UUID
    state: CopyStatus
    limits: InstanceLimits
    task: asyncio.Task | None = None
    base: int = 0

    def progress(self, event: EventMessage) -> None:
        if event.event != "progress":
            return
        try:
            update = _Progress.model_validate_json(event.data)
        except ValidationError:
            return
        if update.bytes <= update.total:
            if self.state.count == 1:
                self.state.total = update.total
            self.state.bytes = max(self.state.bytes, self.base + update.bytes)

    async def prepare(self, target: str) -> None:
        # Use a fresh, short transaction for the actual (possibly numbered) destination.
        async with AsyncSessionFactory() as db:
            user = await db.get(UserAccount, self.owner)
            if user is None or not user.is_active:
                raise ApiError(403, "http.forbidden")
            if self.state.source_agent_id != self.state.destination_agent_id:
                await _agent_context(db, user, self.state.source_agent_id, instance_limits=self.limits, wake=False)
            destination = await _agent_context(db, user, self.state.destination_agent_id, instance_limits=self.limits, wake=False)
            if not destination.agent_writable:
                raise ApiError(403, "http.forbidden")
            await _prepare_mutation(db, user, destination, target)

    async def copy(
        self, source: ComputerStorage, destination: ComputerStorage, item: dict, occupied: set[str] | None,
    ) -> str:
        path, size = item["path"], item["size"]
        src, dst = source.client, destination.client
        target = _normalize_agent_path(_join_path(self.state.folder, item["name"]))

        async def write(target: str) -> None:
            if self.state.status == "cancelling":
                raise asyncio.CancelledError
            await self.prepare(target)
            if source is destination:
                result = await src.request(
                    "filesystem.copy.local", {"path": path, "destination": target},
                    WorkspacePathResult, on_event=self.progress,
                )
                if result.path != target:
                    raise ExecutionClientError("executionAgent.protocolError")
            else:
                await _stream(src, dst, path, target, size, self.progress)

        actual, _ = await _write_destination(
            destination, target, write, rename=True, directory=item["kind"] == "directory", occupied=occupied,
        )
        return actual

    async def run(self, source: ComputerStorage, destination: ComputerStorage, paths: list[str]) -> None:
        state = self.state
        try:
            entries = {}
            occupied = None
            if len(paths) > 1:
                folder = parent(paths[0])
                page = None
                if all(parent(path) == folder for path in paths):
                    page = await _listing(source, folder)
                    if page:
                        entries = {item["path"]: item for item in page["entries"]}
                if source is not destination or folder != state.folder:
                    page = await _listing(destination, state.folder)
                if page and not page["hasMore"]:
                    windows = windows_path(state.folder)
                    occupied = {item["path"].casefold() if windows else item["path"] for item in page["entries"]}
            items = [entries[path] if path in entries else await source.stat(path) for path in paths]
            for item in items:
                if item["kind"] == "directory" and source is destination:
                    continue
                if item["kind"] != "file" or item["size"] is None:
                    raise ApiError(400, "file.notAFile")
            if all(item["kind"] == "file" for item in items):
                state.total = sum(item["size"] for item in items)
            for state.index, item in enumerate(items, 1):
                state.name = item["name"]
                target = await self.copy(source, destination, item, occupied)
                state.completed.append(target)
                self.base = state.bytes = max(state.bytes, self.base + (item["size"] or 0))
                if state.status == "cancelling" and state.index < state.count:
                    raise asyncio.CancelledError
            state.status = "completed"
        except asyncio.CancelledError:
            state.status = "cancelled"
        except (ApiError, ExecutionClientError, ExecutionAgentError, TransferError) as exc:
            state.status, state.error = "failed", exc.code
        except Exception:
            logger.exception("Explorer copy job failed")
            state.status, state.error = "failed", "internal.unexpected"


def _storage(context: _FileContext) -> ComputerStorage:
    assert context.agent_id is not None
    generation = execution_agent_connections.generation(context.agent_id)
    if generation is None:
        raise ApiError(503, "executionAgent.unavailable")
    return ComputerStorage(ExecutionClient(context.agent_id, context.agent_operations, expected_generation=generation))


_jobs: dict[UUID, _Job] = {}


def _finished(job: _Job) -> None:
    if job.state.status == "cancelling":  # Cancelled before the task first ran.
        job.state.status = "cancelled"
    job.task = None
    asyncio.get_running_loop().call_later(60, _jobs.pop, job.state.id, None)


async def start(payload: CopyRequest, user: UserAccount, db: AsyncSession) -> CopyStatus:
    limits = await SettingsStore.load(db, InstanceLimits)
    source = await _agent_context(db, user, payload.source_agent_id, instance_limits=limits)
    local = payload.source_agent_id == payload.destination_agent_id
    destination = source if local else await _agent_context(db, user, payload.destination_agent_id, instance_limits=limits)
    _require_agent_operations(source, "filesystem.stat", "filesystem.copy" if local else "filesystem.export")
    if not local:
        _require_agent_operations(destination, "filesystem.stat", "filesystem.import")
    if not destination.agent_writable:
        raise ApiError(403, "http.forbidden")
    if local:
        supported = "filesystem.copy.local" in source.agent_operations
    else:
        supported = ("filesystem.export.stream" in source.agent_operations
                     and "filesystem.import.stream" in destination.agent_operations)
    if not supported:
        raise ApiError(409, "executionAgent.updateRequired")
    src = _storage(source)
    dst = src if local else _storage(destination)
    active = [job for job in _jobs.values() if job.task is not None]
    if len(active) >= 16 or sum(job.owner == user.id for job in active) >= 3:
        raise ApiError(429, "http.rateLimited")
    state = CopyStatus(source_agent_id=source.agent_id, destination_agent_id=destination.agent_id,
                       folder=payload.folder, count=len(payload.paths), name=payload.paths[0].rsplit("/", 1)[-1])
    job = _jobs[state.id] = _Job(user.id, state, limits)
    job.task = asyncio.create_task(job.run(src, dst, payload.paths))
    job.task.add_done_callback(lambda _: _finished(job))
    return state


def statuses(owner: UUID) -> list[CopyStatus]:
    return [job.state for job in _jobs.values() if job.owner == owner]


def cancel(owner: UUID, job_id: UUID) -> CopyStatus:
    job = _jobs.get(job_id)
    if job is None or job.owner != owner:
        raise ApiError(404, "http.notFound")
    if job.task is not None and job.state.status == "running":
        job.state.status = "cancelling"
        job.task.cancel()
    return job.state


async def shutdown() -> None:
    tasks = [job.task for job in _jobs.values() if job.task is not None]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _jobs.clear()

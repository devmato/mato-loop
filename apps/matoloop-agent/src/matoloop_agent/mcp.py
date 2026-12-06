"""Chat-owned stdio MCP processes with single-operation admission."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
from dataclasses import dataclass, field
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters

from .errors import AgentError
from .mcp_transport import FRAME_ENVELOPE_BYTES, bounded_stdio_client
from .protocol import ArtifactDescriptor, McpCallArguments, McpDiscoverArguments

MAX_CATALOG_BYTES = 32 * 1024 * 1024
MAX_RESULT_BYTES = 16 * 1024 * 1024
# Reserve 15 seconds against the backend's 65/90 second defaults. Cleanup can
# outlive a request (e.g. while spawning); the worker keeps ownership in that case.
DISCOVER_TIMEOUT_SECONDS = 50
CALL_TIMEOUT_SECONDS = 75
CLEANUP_TIMEOUT_SECONDS = 10


@dataclass
class _Job:
    arguments: McpDiscoverArguments
    deadline: float
    future: asyncio.Future
    dispatched: bool = False


@dataclass
class _Session:
    fingerprint: str
    id: str = field(default_factory=lambda: str(uuid4()))
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    stopping: bool = False
    replacing: bool = False
    active: _Job | None = None

    @property
    def busy(self):
        return self.stopping or self.active is not None


class McpProcesses:
    def __init__(self, cache, filesystem, *, max_processes: int = 4):
        self.cache = cache
        self.filesystem = filesystem
        self.max_processes = max_processes
        self.sessions: dict[tuple[str, str, str, bool], _Session] = {}
        self.closing = asyncio.Lock()

    @property
    def maintenance_busy(self):
        return any(not item.task.done() for item in self.sessions.values())

    def _prune(self):
        self.sessions = {
            key: item
            for key, item in self.sessions.items()
            if not item.task.done() or item.active is not None or item.replacing
        }

    def _request_stop(self, item):
        if not item.stopping:
            item.stopping = True
            item.task.cancel()

    async def _stop(self, *items):
        for item in items:
            self._request_stop(item)
        pending = {item.task for item in items if not item.task.done()}
        cancelled = False
        while pending:
            try:
                _, pending = await asyncio.wait(pending)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def close_all(self):
        async with self.closing:
            try:
                await self._stop(*self.sessions.values())
            finally:
                self.sessions.clear()

    async def dispatch(self, operation, arguments, backend_id):
        self._prune()
        if operation == "integration.mcp.manage" and arguments.action == "list":
            return {
                "sessions": [
                    {
                        "connectionId": key[1],
                        "sessionId": key[2],
                        "id": item.id,
                        "busy": item.busy,
                    }
                    for key, item in self.sessions.items()
                    if key[0] == backend_id and not key[3]
                ]
            }
        discover = operation == "integration.mcp.discover"
        scope = (backend_id, arguments.connection_id, arguments.session_id)
        key = (*scope, discover)
        item = self.sessions.get(key)
        other = self.sessions.get((*scope, not discover))
        busy = any(existing is not None and existing.busy for existing in (item, other))
        if operation == "integration.mcp.manage":
            if item is None or item.id != arguments.process_id:
                raise AgentError("integration.changed", "MCP process is no longer current")
            if busy:
                raise AgentError("mcp.busy", "MCP process has an active operation")
            await self._stop(item)
            if self.sessions.get(key) is item:
                self.sessions.pop(key, None)
            return {"closed": True}

        # Admission runs without yielding: an operation owns its key until its
        # artifact is ready. Discovery uses a separate, one-shot process.
        if busy:
            raise AgentError("mcp.busy", "MCP process has an active operation")
        if self.closing.locked():
            raise AgentError("mcp.unavailable", "MCP processes are stopping")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (DISCOVER_TIMEOUT_SECONDS if discover else CALL_TIMEOUT_SECONDS)
        job = _Job(arguments, deadline, loop.create_future())
        try:
            async with asyncio.timeout_at(deadline):
                self.filesystem.resolve_directory(arguments.working_directory)
                material = arguments.model_dump(exclude={"name", "arguments", "output_schema"})
                fingerprint = hashlib.sha256(
                    json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                if item is not None and item.fingerprint != fingerprint:
                    # Keep the old slot reserved until cleanup finishes, without
                    # blocking other keys or waiting past the call deadline.
                    item.replacing = True
                    self._request_stop(item)
                    try:
                        await asyncio.wait({item.task})
                    finally:
                        item.replacing = False
                    if self.closing.locked() or self.sessions.get(key) is not item:
                        raise AgentError("mcp.unavailable", "MCP process stopped")
                    self.sessions.pop(key)
                    item = None
                if loop.time() >= deadline:
                    raise TimeoutError
                started = item is None
                if item is None:
                    if len(self.sessions) >= self.max_processes:
                        raise AgentError("mcp.processLimitReached", "MCP process limit reached")
                    item = self.sessions[key] = _Session(fingerprint)
                    item.task = asyncio.create_task(self._worker(item, arguments, discover))
                    # Cancellation before the worker's first step skips its cleanup.
                    item.task.add_done_callback(lambda task: self._finish_unstarted(item, task))
                item.active = job
                item.ready.set()
                payload = await job.future
                limit = MAX_CATALOG_BYTES if discover else MAX_RESULT_BYTES
                data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()
                if len(data) > limit:
                    raise AgentError("mcp.responseTooLarge", "MCP result exceeds its size limit")
                identifier = str(uuid4())
                artifact = ArtifactDescriptor(
                    artifactId=identifier,
                    backendId=backend_id,
                    sessionId=arguments.session_id,
                    path=f"mcp/{identifier}.json",
                    filename="mcp-result.json",
                    size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    contentType="application/json",
                )
                if loop.time() >= deadline:
                    raise TimeoutError
                await asyncio.to_thread(self.cache.store, artifact, io.BytesIO(data))
                if loop.time() >= deadline:
                    raise TimeoutError
        except (TimeoutError, asyncio.CancelledError) as exc:
            if item is not None and item.active is job and job.future.cancelled():
                if isinstance(exc, asyncio.CancelledError):
                    await self._stop(item)
                else:
                    self._request_stop(item)
                    await asyncio.wait({item.task}, timeout=CLEANUP_TIMEOUT_SECONDS)
            if isinstance(exc, asyncio.CancelledError):
                raise
            if job.dispatched:
                raise AgentError("mcp.outcomeUnknown", "MCP tool outcome is unknown") from None
            raise AgentError("mcp.timeout", "MCP operation timed out") from None
        finally:
            if item is not None and item.active is job:
                try:
                    if discover and not item.stopping:
                        self._request_stop(item)
                        await asyncio.wait({item.task}, timeout=CLEANUP_TIMEOUT_SECONDS)
                finally:
                    item.active = None
                    if item.task.done() and self.sessions.get(key) is item:
                        self.sessions.pop(key)
        return {
            "artifact": artifact.model_dump(by_alias=True),
            "session": {"id": item.id, "started": started},
        }

    @staticmethod
    def _finish_unstarted(item, task):
        if task.cancelled() and item.active is not None and not item.active.future.done():
            item.active.future.set_exception(AgentError("mcp.unavailable", "MCP process stopped"))

    async def _discover(self, client):
        tools, cursors, cursor, size = [], set(), None, 2
        while True:
            result = await client.list_tools(cursor=cursor)
            for tool in result.tools:
                item = {
                    "name": tool.name,
                    "title": tool.title,
                    "description": tool.description or "",
                    "input_schema": tool.inputSchema,
                    "output_schema": tool.outputSchema,
                    "annotations": {
                        name: getattr(tool.annotations, name, None)
                        for name in (
                            "readOnlyHint",
                            "destructiveHint",
                            "idempotentHint",
                            "openWorldHint",
                        )
                    },
                }
                size += len(json.dumps(item, ensure_ascii=True, allow_nan=False).encode()) + 1
                if size > MAX_CATALOG_BYTES:
                    raise AgentError("mcp.responseTooLarge", "MCP catalog exceeds its size limit")
                tools.append(item)
            cursor = result.nextCursor
            if cursor is None:
                return tools
            if cursor in cursors:
                raise AgentError("mcp.invalidResponse", "MCP catalog cursor repeated")
            cursors.add(cursor)
            size += len(cursor.encode())

    async def _worker(self, item, args, discover):
        failure = "mcp.startFailed"
        loop = asyncio.get_running_loop()
        try:
            params = StdioServerParameters(
                command=args.executable,
                args=args.args,
                cwd=args.working_directory,
                env=args.environment,
            )
            del args
            limit = MAX_CATALOG_BYTES if discover else MAX_RESULT_BYTES
            async with bounded_stdio_client(
                params, limit + FRAME_ENVELOPE_BYTES, item.ready.set
            ) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    failure = "mcp.unavailable"
                    while True:
                        await item.ready.wait()
                        item.ready.clear()
                        # The SDK handles EOF for in-flight RPCs; the transport
                        # wakeup also lets us reap a process with no pending RPC.
                        if read.statistics().open_send_streams == 0:
                            item.stopping = True
                            return
                        current = item.active
                        if current is None or current.future.done():
                            continue
                        future = current.future
                        if loop.time() >= current.deadline:
                            item.stopping = True
                            future.set_exception(
                                AgentError("mcp.timeout", "MCP operation timed out")
                            )
                            return
                        arguments = current.arguments
                        if isinstance(arguments, McpCallArguments):
                            client._tool_output_schemas[arguments.name] = arguments.output_schema
                            current.dispatched = True
                            result = await client.call_tool(
                                arguments.name, arguments=arguments.arguments
                            )
                            payload = result.model_dump(
                                mode="json", by_alias=True, exclude_none=True
                            )
                            del result
                        else:
                            payload = await self._discover(client)
                        if not future.done():
                            future.set_result(payload)
                        # The next operation may not arrive for a long time.
                        del current, arguments, future, payload
        except BaseException as exc:
            if item.active is not None and item.active.dispatched:
                failure = "mcp.outcomeUnknown"
            # Task groups wrap transport and discovery failures. Only controlled
            # codes may cross this boundary; never log or expose exception text.
            remaining = [exc]
            while remaining:
                error = remaining.pop()
                if isinstance(error, BaseExceptionGroup):
                    remaining.extend(reversed(error.exceptions))
                elif isinstance(error, AgentError) and error.code in {
                    "mcp.responseTooLarge",
                    "mcp.invalidResponse",
                }:
                    failure = error.code
                    break
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            if item.active is not None:
                future = item.active.future
                if not future.done():
                    message = "MCP process stopped"
                    if failure == "mcp.startFailed":
                        message = "MCP process could not start or initialize"
                    future.set_exception(AgentError(failure, message))

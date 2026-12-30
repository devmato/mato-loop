from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi import WebSocket
from pydantic import ValidationError

from mato_loop_backend.change_events import change_events
from mato_loop_backend.execution.protocol import (
    EXPLORER_COPY_OPERATIONS,
    INTERACTIVE_SHELL_RUN_OPERATION,
    MAX_EVENT_BYTES,
    MAX_MESSAGE_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_REQUEST_BYTES,
    MCP_MANAGE_OPERATION,
    UPDATE_OPERATIONS,
    CancelMessage,
    EventMessage,
    HelloMessage,
    RequestMessage,
    ResponseMessage,
    SystemInfo,
    WelcomeMessage,
)
from mato_loop_backend.execution.signing import AgentSigner

EventHandler = Callable[[EventMessage], Awaitable[None] | None]
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
CANCEL_SEND_TIMEOUT_SECONDS = 1.0
COPY_CANCEL_TIMEOUT_SECONDS = 30.0
MAX_IGNORED_REQUESTS = 1_024
_MUTATING_FILESYSTEM_OPERATIONS = {
    *EXPLORER_COPY_OPERATIONS,
    "filesystem.copy",
    "filesystem.delete",
    "filesystem.edit",
    "filesystem.export",
    "filesystem.import",
    "filesystem.mkdir",
    "filesystem.move",
    "filesystem.patch",
    "filesystem.rename",
    "filesystem.upsert",
    "filesystem.write",
    "git.branch",
    "git.worktree",
    "git.worktree.remove",
}


class ExecutionAgentError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def disconnect_error_code(
    operation: str, dispatched: bool, *, mcp_close: bool = False
) -> str:
    if not dispatched:
        return "executionAgent.unavailable"
    if operation == "integration.mcp.call" or (operation == MCP_MANAGE_OPERATION and mcp_close):
        return "mcp.outcomeUnknown"
    if operation in {
        "integration.browser.execute", "integration.browser.setup",
        "integration.browser.setupwrite", "integration.browser.open", "integration.browser.openview",
        "integration.browser.close", "integration.browser.profile",
        "integration.browser.file", "integration.browser.navigation",
        "integration.browser.files", "integration.browser.upload",
    }:
        return "browser.outcomeUnknown"
    if operation in _MUTATING_FILESYSTEM_OPERATIONS:
        return "executionAgent.outcomeUnknown"
    if operation in UPDATE_OPERATIONS:
        return "executionAgent.outcomeUnknown"
    if operation.startswith("shell.") or operation == "terminal.run":
        return "process.outcomeUnknown"
    return "executionAgent.unavailable"


@dataclass(slots=True)
class _PendingRequest:
    operation: str
    future: asyncio.Future[ResponseMessage]
    event_handler: EventHandler | None = None
    dispatched: bool = False
    output_bytes: int = 0
    mcp_close: bool = False
    idle_deadline: asyncio.Timeout | None = None


@dataclass(slots=True)
class _Connection:
    websocket: WebSocket
    generation: int
    operations: frozenset[str]
    owner_id: UUID | None
    signer: AgentSigner | None
    system_info: SystemInfo | None = None
    pending: dict[UUID, _PendingRequest] = field(default_factory=dict)
    ignored: dict[UUID, None] = field(default_factory=dict)
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, payload: str) -> None:
        # Welcome precedes publication. All subsequent frames hold send_lock.
        await self.websocket.send_text(self.signer.frame(payload) if self.signer else payload)


class ExecutionAgentConnectionManager:
    def __init__(
        self, *, default_timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    ) -> None:
        if default_timeout <= 0:
            raise ValueError("default timeout must be positive")
        self.default_timeout = default_timeout
        self._connections: dict[UUID, _Connection] = {}
        self._generation = 0
        self._lock = asyncio.Lock()

    def is_connected(self, agent_id: UUID) -> bool:
        return agent_id in self._connections

    def connected_with(self, operation: str) -> list[UUID]:
        return [agent_id for agent_id, connection in self._connections.items() if operation in connection.operations]

    def snapshot(self, agent_id: UUID) -> frozenset[str] | None:
        connection = self._connections.get(agent_id)
        return connection.operations if connection and connection.signer else None

    def generation(self, agent_id: UUID) -> int | None:
        connection = self._connections.get(agent_id)
        return connection.generation if connection else None

    def system_info(self, agent_id: UUID) -> SystemInfo | None:
        connection = self._connections.get(agent_id)
        return connection.system_info if connection else None

    def transfer_url(self, agent_id: UUID, ticket_id: UUID) -> str:
        connection = self._connections.get(agent_id)
        if connection is None:
            raise ExecutionAgentError("executionAgent.unavailable")
        websocket_url = urlsplit(str(connection.websocket.url))
        suffix = "/execution-agents/connect"
        if not websocket_url.path.endswith(suffix):
            raise ExecutionAgentError("executionAgent.protocolError")
        path = (
            websocket_url.path[: -len(suffix)]
            + f"/workspace/transfers/{ticket_id}"
        )
        return urlunsplit(
            (
                "https" if websocket_url.scheme == "wss" else "http",
                websocket_url.netloc,
                path,
                "",
                "",
            )
        )

    async def register(self, hello: HelloMessage, websocket: WebSocket, *, owner_id: UUID | None = None) -> None:
        signer = None
        if hello.protocol_version != 1:
            if hello.nonce is None:
                raise ExecutionAgentError("executionAgent.protocolError")
            signer = AgentSigner(hello.agent_id, hello.nonce)
        connection = _Connection(
            websocket=websocket,
            generation=0,
            operations=hello.effective_operations,
            owner_id=owner_id,
            signer=signer,
            system_info=hello.system_info if signer else None,
        )
        welcome = WelcomeMessage(
            agent_id=hello.agent_id, protocol_version=hello.protocol_version,
            signing_key=signer.public_key if signer else None,
        )
        await connection.send(welcome.model_dump_json(by_alias=True, exclude_none=True))
        async with self._lock:
            self._generation += 1
            connection.generation = self._generation
            old = self._connections.get(hello.agent_id)
            self._connections[hello.agent_id] = connection
            if old is None or old.operations != connection.operations or bool(old.signer) != bool(signer):
                self._publish_status(connection)
        if old is not None:
            self._fail_connection(old, "executionAgent.replaced")
            try:
                await old.websocket.close(code=4001, reason="Replaced by a newer connection")
            except Exception:
                pass

    async def unregister(
        self,
        agent_id: UUID,
        websocket: WebSocket,
        *,
        error_code: str | None = None,
    ) -> None:
        async with self._lock:
            connection = self._connections.get(agent_id)
            if connection is None or connection.websocket is not websocket:
                return
            del self._connections[agent_id]
            self._publish_status(connection)
        self._fail_connection(connection, error_code)

    async def close(self, agent_id: UUID) -> None:
        async with self._lock:
            connection = self._connections.pop(agent_id, None)
            if connection is not None:
                self._publish_status(connection)
        if connection is None:
            return
        self._fail_connection(connection, "executionAgent.revoked")
        try:
            await connection.websocket.close(code=4003, reason="Agent access revoked")
        except Exception:
            pass

    @staticmethod
    def _publish_status(connection: _Connection) -> None:
        if connection.owner_id is not None:
            change_events.publish(connection.owner_id, {("execution_agent_status", None)})

    async def request(
        self,
        agent_id: UUID,
        operation: str,
        arguments: dict[str, Any],
        *,
        timeout: float | None = None,
        on_event: EventHandler | None = None,
        expected_generation: int | None = None,
        request_id: UUID | None = None,
        on_dispatched: Callable[[], None] | None = None,
    ) -> ResponseMessage:
        request = RequestMessage(id=request_id or uuid4(), operation=operation, arguments=arguments)
        payload = request.model_dump_json(by_alias=True)
        if len(payload.encode("utf-8")) > MAX_REQUEST_BYTES:
            raise ExecutionAgentError("executionAgent.requestTooLarge")
        async with self._lock:
            connection = self._connections.get(agent_id)
            if connection is None:
                raise ExecutionAgentError("executionAgent.unavailable")
            if expected_generation is not None and connection.generation != expected_generation:
                raise ExecutionAgentError("executionAgent.replaced")
            if operation not in connection.operations:
                raise ExecutionAgentError("executionAgent.operationUnavailable")
            # V1 migration only: maintenance.start also supports uninstall.
            if connection.signer is None and request.arguments.get("action") != "update":
                raise ExecutionAgentError("executionAgent.operationUnavailable")
            generation = connection.generation
            pending = _PendingRequest(
                operation=operation,
                future=asyncio.get_running_loop().create_future(),
                event_handler=on_event,
                mcp_close=operation == MCP_MANAGE_OPERATION and arguments.get("action") == "close",
            )
            connection.pending[request.id] = pending

        effective_timeout = timeout if timeout is not None else self.default_timeout
        if effective_timeout <= 0:
            await self._abandon(agent_id, connection, generation, request.id)
            raise ValueError("timeout must be positive")
        try:
            async with asyncio.timeout(effective_timeout) as deadline:
                async with connection.send_lock:
                    # A queued command must not outlive its owner's access, even if
                    # the group change has not yet finished closing this socket.
                    if connection.owner_id is not None:
                        from mato_loop_backend.db.session import AsyncSessionFactory
                        from mato_loop_backend.execution.provisioning import owned_computer

                        async with AsyncSessionFactory() as db:
                            if await owned_computer(db, connection.owner_id, agent_id) is None:
                                raise ExecutionAgentError("executionAgent.unavailable")
                    async with self._lock:
                        if (
                            self._connections.get(agent_id) is not connection
                            or connection.generation != generation
                        ):
                            raise ExecutionAgentError("executionAgent.replaced")
                    pending.dispatched = True
                    await connection.send(payload)
                    if on_dispatched is not None:
                        on_dispatched()
                if operation == INTERACTIVE_SHELL_RUN_OPERATION and timeout is None:
                    # Bound dispatch, but let the Agent enforce any configured process cap.
                    deadline.reschedule(None)
                elif operation in EXPLORER_COPY_OPERATIONS:
                    # Long transfers are limited by inactivity, not by their total duration.
                    pending.idle_deadline = deadline
                    deadline.reschedule(asyncio.get_running_loop().time() + 180)
                return await asyncio.shield(pending.future)
        except TimeoutError as exc:
            await self._abandon(agent_id, connection, generation, request.id)
            code = disconnect_error_code(operation, pending.dispatched, mcp_close=pending.mcp_close)
            raise ExecutionAgentError(
                code if code.endswith("outcomeUnknown") else "executionAgent.timeout"
            ) from exc
        except asyncio.CancelledError:
            if operation in EXPLORER_COPY_OPERATIONS and pending.dispatched:
                # The Agent may already have published the file. Keep the response correlated
                # until it confirms cleanup, reports a failure or returns the committed result.
                pending.idle_deadline = None
                try:
                    async with asyncio.timeout(COPY_CANCEL_TIMEOUT_SECONDS):
                        if not pending.future.done():
                            await self._send_cancel(agent_id, connection, generation, request.id)
                        result = await asyncio.shield(pending.future)
                except (TimeoutError, asyncio.CancelledError) as exc:
                    self._remember_ignored(connection, request.id)
                    raise ExecutionAgentError("executionAgent.outcomeUnknown") from exc
                if result.error and result.error.code == "operation.cancelled":
                    raise
                return result
            await self._abandon(agent_id, connection, generation, request.id)
            raise
        except ExecutionAgentError:
            raise
        except Exception as exc:
            raise ExecutionAgentError(
                disconnect_error_code(operation, pending.dispatched, mcp_close=pending.mcp_close)
            ) from exc
        finally:
            async with self._lock:
                removed = connection.pending.pop(request.id, None)
                if removed is not None and not removed.future.done():
                    removed.future.cancel()
            if pending.future.done() and not pending.future.cancelled():
                pending.future.exception()

    async def cancel(self, agent_id: UUID, request_id: UUID) -> bool:
        async with self._lock:
            connection = self._connections.get(agent_id)
            if connection is None:
                return False
            pending = connection.pending.get(request_id)
            if pending is None or not pending.dispatched:
                return False
            generation = connection.generation
        return await self._send_cancel(
            agent_id, connection, generation, request_id
        )

    async def _send_cancel(
        self,
        agent_id: UUID,
        connection: _Connection,
        generation: int,
        request_id: UUID,
    ) -> bool:
        if connection.signer is None:
            return False
        payload = CancelMessage(id=request_id).model_dump_json(by_alias=True)
        try:
            async with connection.send_lock:
                async with self._lock:
                    if (
                        self._connections.get(agent_id) is not connection
                        or connection.generation != generation
                    ):
                        return False
                await connection.send(payload)
        except Exception:
            return False
        return True

    async def _abandon(
        self,
        agent_id: UUID,
        connection: _Connection,
        generation: int,
        request_id: UUID,
    ) -> None:
        async with self._lock:
            pending = connection.pending.pop(request_id, None)
            self._remember_ignored(connection, request_id)
            should_cancel = (
                pending is not None
                and pending.dispatched
                and not pending.future.done()
                and self._connections.get(agent_id) is connection
                and connection.generation == generation
            )
            if pending is not None and not pending.future.done():
                pending.future.cancel()
        if should_cancel:
            with suppress(Exception):
                await asyncio.wait_for(
                    self._send_cancel(
                        agent_id, connection, generation, request_id
                    ),
                    CANCEL_SEND_TIMEOUT_SECONDS,
                )

    async def receive(self, agent_id: UUID, websocket: WebSocket, raw: str) -> None:
        if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise ExecutionAgentError("executionAgent.responseTooLarge")
        try:
            message_type = json.loads(raw).get("type")
            if message_type == "event":
                message: EventMessage | ResponseMessage = EventMessage.model_validate_json(raw)
            elif message_type == "response":
                message = ResponseMessage.model_validate_json(raw)
            else:
                raise ValueError("invalid inbound message type")
        except (AttributeError, TypeError, ValueError, ValidationError) as exc:
            raise ExecutionAgentError("executionAgent.protocolError") from exc

        async with self._lock:
            connection = self._connections.get(agent_id)
            if connection is None or connection.websocket is not websocket:
                raise ExecutionAgentError("executionAgent.replaced")
            pending = connection.pending.get(message.id)
            if pending is None:
                if message.id in connection.ignored:
                    return
                raise ExecutionAgentError("executionAgent.protocolError")
            if pending.future.done():
                raise ExecutionAgentError("executionAgent.protocolError")
            if isinstance(message, ResponseMessage):
                pending.future.set_result(message)
                return

            event_bytes = len(message.data.encode("utf-8"))
            if message.event == "progress":
                # Only Explorer copies emit transient counters; these are never accumulated as output.
                if pending.operation not in EXPLORER_COPY_OPERATIONS or event_bytes > 128:
                    raise ExecutionAgentError("executionAgent.protocolError")
                if pending.idle_deadline is not None and not pending.idle_deadline.expired():
                    pending.idle_deadline.reschedule(asyncio.get_running_loop().time() + 180)
            else:
                # Empty events still consume budget so they cannot bypass the output limit.
                pending.output_bytes += max(1, event_bytes)
            if event_bytes > MAX_EVENT_BYTES or pending.output_bytes > MAX_OUTPUT_BYTES:
                raise ExecutionAgentError("process.outputTooLarge")
            event_handler = pending.event_handler
        if event_handler is not None:
            result = event_handler(message)
            if inspect.isawaitable(result):
                await result

    def request_ids(self, agent_id: UUID) -> tuple[UUID, ...]:
        connection = self._connections.get(agent_id)
        return tuple(connection.pending) if connection else ()

    @staticmethod
    def _remember_ignored(connection: _Connection, request_id: UUID) -> None:
        connection.ignored[request_id] = None
        if len(connection.ignored) > MAX_IGNORED_REQUESTS:
            connection.ignored.pop(next(iter(connection.ignored)))

    @staticmethod
    def _fail_connection(connection: _Connection, code: str | None) -> None:
        for pending in connection.pending.values():
            if pending.future.done():
                continue
            disconnect_code = disconnect_error_code(
                pending.operation, pending.dispatched, mcp_close=pending.mcp_close
            )
            pending.future.set_exception(
                ExecutionAgentError(
                    disconnect_code
                    if disconnect_code.endswith("outcomeUnknown")
                    else code or disconnect_code
                )
            )


execution_agent_connections = ExecutionAgentConnectionManager()

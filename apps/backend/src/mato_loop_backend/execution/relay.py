from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

from .transfers import TransferError, TransferGrant, TransferTicketStore

_IDLE_SECONDS = 60
_CHUNK_BYTES = 256 * 1024
_QUEUE_SLOTS = 16  # At most 4 MiB queued, even with oversized input chunks.


class Relay:
    def __init__(self, size: int) -> None:
        if size < 0:
            raise TransferError("transfer.tooLarge")
        self.size = size
        self.upload = TransferGrant(uuid4(), secrets.token_urlsafe(48))
        self.download = TransferGrant(uuid4(), secrets.token_urlsafe(48))
        self._queue = asyncio.Queue[bytes](_QUEUE_SLOTS)
        self._ready = asyncio.Event()
        self._sha256 = ""
        self.digest_header = ""
        self.validated = False
        self.delivered = False
        self._failure: str | None = None
        self._upload_deadline: asyncio.Timeout | None = None

    def _check(self) -> None:
        if self._failure:
            raise TransferError(self._failure)

    def _abort(self, code: str) -> None:
        if self._failure:
            return
        self._failure = code
        self._ready.set()
        # Interrupt an upload even when blocked inside the HTTP body iterator.
        if self._upload_deadline and not self._upload_deadline.expired():
            self._upload_deadline.reschedule(0)
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(b"")  # Wake a blocked download to observe the error.

    async def digest(self) -> str:
        # The caller monitors source progress during pre-hashing, before HTTP starts.
        await self._ready.wait()
        self._check()
        return self._sha256

    async def receive(
        self,
        chunks: AsyncIterable[bytes],
        *,
        content_length: int | None,
        digest_header: str | None,
    ) -> None:
        self._check()
        try:
            if content_length != self.size or not digest_header:
                raise TransferError("transfer.invalidContent")
            self._sha256 = TransferTicketStore._digest_sha256(digest_header)
            self.digest_header = digest_header
            # With zero length, HTTP headers alone can complete the download.
            if self.size:
                self._ready.set()
            async with asyncio.timeout(_IDLE_SECONDS) as deadline:
                self._upload_deadline = deadline
                try:
                    await self._forward(chunks, deadline)
                finally:
                    self._upload_deadline = None
            self.validated = True
            self._ready.set()
        except asyncio.CancelledError:
            self._abort("transfer.invalidContent")
            raise
        except Exception as exc:
            code = "transfer.expired" if isinstance(exc, TimeoutError) else "transfer.invalidContent"
            self._abort(code)
            raise TransferError(self._failure or code) from exc

    async def _forward(self, chunks: AsyncIterable[bytes], deadline: asyncio.Timeout) -> None:
        loop = asyncio.get_running_loop()
        digest = hashlib.sha256()
        received = 0
        tail = b""
        async for chunk in chunks:
            self._check()
            if not chunk:
                continue
            received += len(chunk)
            if received > self.size:
                raise TransferError("transfer.invalidContent")
            digest.update(chunk)
            # A Content-Length client can commit without waiting for HTTP EOF.
            if received == self.size:
                tail = chunk[-1:]
            end = len(chunk) - len(tail)
            for start in range(0, end, _CHUNK_BYTES):
                await self._queue.put(chunk[start : min(start + _CHUNK_BYTES, end)])
                self._check()
                deadline.reschedule(loop.time() + _IDLE_SECONDS)
        self._check()
        if received != self.size or digest.hexdigest() != self._sha256:
            raise TransferError("transfer.invalidContent")
        if tail:
            await self._queue.put(tail)
            self._check()

    async def stream(self) -> AsyncIterator[bytes]:
        remaining = self.size
        try:
            self._check()
            self.delivered = remaining == 0
            while remaining:
                async with asyncio.timeout(_IDLE_SECONDS):
                    chunk = await self._queue.get()
                self._check()
                remaining -= len(chunk)
                self.delivered = remaining == 0
                yield chunk
        except TimeoutError as exc:
            self._abort("transfer.expired")
            raise TransferError("transfer.expired") from exc
        finally:
            if remaining:
                self._abort("transfer.invalidContent")


class RelayStore:
    """One-shot grants local to the event loop serving both HTTP requests."""

    def __init__(self) -> None:
        self._tickets: dict[UUID, tuple[Relay, UUID, str]] = {}

    @contextmanager
    def open(self, source_id: UUID, destination_id: UUID, size: int) -> Iterator[Relay]:
        relay = Relay(size)
        self._tickets[relay.upload.ticket_id] = (relay, source_id, "upload")
        self._tickets[relay.download.ticket_id] = (relay, destination_id, "download")
        try:
            yield relay
        finally:
            self._tickets.pop(relay.upload.ticket_id, None)
            self._tickets.pop(relay.download.ticket_id, None)
            relay._abort("transfer.invalidTicket")

    def contains(self, ticket_id: UUID) -> bool:
        return ticket_id in self._tickets

    def claim(self, ticket_id: UUID, token: str, direction: str, *, owner_id: UUID) -> Relay:
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            raise TransferError("transfer.invalidTicket")
        relay, owner, expected_direction = ticket
        grant = relay.upload if direction == "upload" else relay.download
        if (
            owner_id != owner
            or direction != expected_direction
            or not secrets.compare_digest(grant.token.encode(), token.encode())
            or (direction == "download" and not relay._ready.is_set())
        ):
            raise TransferError("transfer.invalidTicket")
        relay._check()
        if direction == "download" and relay.size == 0:
            relay.delivered = True  # Empty downloads can finish before the first body iteration.
        del self._tickets[ticket_id]
        return relay


relays = RelayStore()

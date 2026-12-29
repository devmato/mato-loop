"""Per-request byte accounting and cooperative cancellation for Explorer copies."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
import time
from contextlib import asynccontextmanager, suppress
from typing import BinaryIO

from .errors import AgentError

CHUNK_SIZE = 1024 * 1024


def check_source(before: os.stat_result, after: os.stat_result) -> None:
    if (
        not os.path.samestat(before, after)
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_ctime_ns != after.st_ctime_ns
    ):
        raise AgentError("file.changed", "Source changed during copy")


class CopyProgress:
    def __init__(self, limit: int | None) -> None:
        self.limit = limit
        self.total = 0
        self.copied = 0
        self.entries = 0
        self.cancelled = threading.Event()

    def check(self) -> None:
        if self.cancelled.is_set():
            raise asyncio.CancelledError

    def start(self, total: int) -> None:
        self.check()
        if self.limit is not None and total > self.limit:
            raise AgentError("transfer.tooLarge", "Transfer exceeds the configured limit")
        self.total = total

    def advance(self, count: int) -> None:
        self.check()
        if self.copied + count > self.total:
            raise AgentError("file.changed", "Source grew during copy")
        self.copied += count

    def verify(self) -> None:
        self.check()
        if self.copied != self.total:
            raise AgentError("file.changed", "Source size changed during copy")

    def copy_file(self, reader: BinaryIO, writer: BinaryIO) -> None:
        before = os.fstat(reader.fileno())
        staged = os.fstat(writer.fileno())
        start = self.copied
        while chunk := reader.read(CHUNK_SIZE):
            self.check()
            check_source(staged, os.fstat(writer.fileno()))
            writer.write(chunk)
            staged = os.fstat(writer.fileno())
            self.advance(len(chunk))
        check_source(staged, os.fstat(writer.fileno()))
        check_source(before, os.fstat(reader.fileno()))
        if self.copied - start != before.st_size:
            raise AgentError("file.changed", "Source size changed during copy")

    def prehash(self, reader: BinaryIO, metadata: os.stat_result) -> str:
        self.start(metadata.st_size)
        digest = hashlib.sha256()
        size = 0
        while chunk := reader.read(CHUNK_SIZE):
            self.check()
            size += len(chunk)
            if size > self.total:
                raise AgentError("file.changed", "Source grew during hashing")
            digest.update(chunk)
        check_source(metadata, os.fstat(reader.fileno()))
        if size != self.total:
            raise AgentError("file.changed", "Source size changed during hashing")
        reader.seek(0)
        return digest.hexdigest()

    async def work(self, function, *args, **kwargs):
        # Never close a handle while a worker is still using it. Let a publication
        # that already committed return its real result, as for other mutations.
        worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        while not worker.done():
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                self.cancelled.set()
        return worker.result()

    @asynccontextmanager
    async def opened(self, context):
        handle = await self.work(context.__enter__)
        try:
            self.check()
            yield handle
            self.check()
        except BaseException as exc:
            await self.work(context.__exit__, type(exc), exc, exc.__traceback__)
            raise
        else:
            await self.work(context.__exit__, None, None, None)

    @asynccontextmanager
    async def reporting(self, stream):
        if stream is None:
            yield self
            return

        last = None
        sent_at = 0.0

        async def report() -> None:
            nonlocal last, sent_at
            current = (self.copied, self.total)
            if current != last or time.monotonic() - sent_at >= 30:
                await stream("progress", json.dumps({"bytes": current[0], "total": current[1]}))
                last, sent_at = current, time.monotonic()

        async def monitor() -> None:
            # Also keep the request active during prehash and slow disk flushes.
            while True:
                await asyncio.sleep(0.4)
                await report()

        reporter = asyncio.create_task(monitor())
        try:
            yield self
        finally:
            reporter.cancel()
            with suppress(asyncio.CancelledError):
                await reporter
        # A cancellation during this last event must not undo the committed result.
        with suppress(asyncio.CancelledError):
            await report()

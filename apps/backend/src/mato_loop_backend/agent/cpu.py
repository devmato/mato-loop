"""Share isolated sequence matching across chat turns. Only line ordinals cross IPC."""

import asyncio
import json
import logging
import os
import sys
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from contextvars import Context
from pathlib import Path
from uuid import UUID

from mato_loop_backend.agent import snapshot_worker

_CGROUP = Path("/sys/fs/cgroup")
_MEMINFO = Path("/proc/meminfo")


def _capacity(root: Path = _CGROUP, meminfo: Path = _MEMINFO) -> int:
    """Leave one CPU and 256 MiB free, with 64 MiB per small stdlib worker."""
    try:
        cpus = len(os.sched_getaffinity(0))
        available = next(int(line.split()[1]) * 1024 for line in meminfo.read_text().splitlines()
                         if line.startswith("MemAvailable:"))
        if (root / "cgroup.controllers").exists():
            quota, period = (root / "cpu.max").read_text().split()
            limit, usage = root / "memory.max", root / "memory.current"
        else:
            quota = (root / "cpu/cpu.cfs_quota_us").read_text().strip()
            period = (root / "cpu/cpu.cfs_period_us").read_text()
            limit, usage = root / "memory/memory.limit_in_bytes", root / "memory/memory.usage_in_bytes"
        if quota not in {"max", "-1"}:
            cpus = min(cpus, int(quota) // int(period))
        if (maximum := limit.read_text().strip()) != "max":
            available = min(available, int(maximum) - int(usage.read_text()))
        return max(0, min(4, cpus - 1, (available // 2**20 - 256) // 64))
    except (AttributeError, OSError, StopIteration, ValueError, IndexError, ZeroDivisionError):
        return 0


class _Pool:
    def __init__(self) -> None:
        self.pending: OrderedDict[UUID, deque[tuple[bytes, asyncio.Future]]] = OrderedDict()
        self.ready = asyncio.Event()
        self.workers: set[asyncio.Task] = set()
        self.closing: set[asyncio.Task] = set()
        self.busy = self.limit = 0
        self.retry_at = 0.0

    async def submit(self, owner: UUID, payload: bytes, capacity: int) -> list[str] | None:
        loop = asyncio.get_running_loop()
        if loop.time() < self.retry_at:
            return None
        if not capacity:
            self.stop(loop.time() + 1)
            return None
        self.limit = capacity
        self.ready.set()
        waiting = sum(map(len, self.pending.values()))
        if waiting >= 32:
            return None
        result = loop.create_future()
        self.pending.setdefault(owner, deque()).append((payload, result))
        if len(self.workers) < min(capacity, self.busy + waiting + 1):
            self.workers.add(asyncio.create_task(self._run(), context=Context()))
        return await result

    def _next(self):
        owner, queue = self.pending.popitem(last=False)
        job = queue.popleft()
        if queue:
            self.pending[owner] = queue
        return job

    def stop(self, retry_at: float = float("inf")) -> None:
        self.retry_at = retry_at
        self.limit = 0
        self.ready.set()
        while self.pending:
            _, result = self._next()
            if not result.done():
                result.set_result(None)

    async def _run(self) -> None:
        process = None
        loop = asyncio.get_running_loop()
        idle_until = loop.time() + 30
        try:
            while len(self.workers) <= self.limit:
                if not self.pending:
                    self.ready.clear()
                    try:
                        # Waking up for another worker's job is not activity.
                        async with asyncio.timeout_at(idle_until):
                            await self.ready.wait()
                    except TimeoutError:
                        if not self.pending:
                            break
                    continue
                payload, result = self._next()
                if result.cancelled():
                    continue
                self.busy += 1
                rows = None
                try:
                    async with asyncio.timeout(15):
                        if process is None:
                            process = await asyncio.create_subprocess_exec(
                                sys.executable, "-I", "-S", snapshot_worker.__file__, env={},
                                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                stderr=asyncio.subprocess.DEVNULL, limit=2**20,
                            )
                        process.stdin.write(payload)
                        await process.stdin.drain()
                        rows = json.loads(await process.stdout.readline())
                except (OSError, RuntimeError, ValueError):
                    logging.getLogger(__name__).warning("Snapshot CPU worker unavailable; using local matching")
                    self.stop(max(self.retry_at, asyncio.get_running_loop().time() + 30))
                finally:
                    self.busy -= 1
                    idle_until = loop.time() + 30
                    if not result.done():
                        result.set_result(rows)
        finally:
            task = asyncio.current_task()
            self.workers.discard(task)
            if process is not None:
                self.closing.add(task)
                try:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
                finally:
                    self.closing.discard(task)


_pools: dict[asyncio.AbstractEventLoop, _Pool] = {}


@asynccontextmanager
async def cpu_pool():
    loop = asyncio.get_running_loop()
    pool = _pools[loop] = _Pool()
    try:
        yield pool
    finally:
        del _pools[loop]
        pool.stop()
        await asyncio.gather(*pool.workers, *pool.closing)


def _encode(before: list[str], after: list[str]) -> tuple[bytes, list[str], int]:
    # Exact equality, including duplicate lines, without exposing even stable hashes.
    ids: dict[str, str] = {}
    encoded = [[ids.setdefault(line, str(len(ids))) for line in lines] for lines in (before, after)]
    return json.dumps(encoded).encode() + b"\n", list(ids), _capacity()


async def snapshot_diff(owner: UUID, before: list[str], after: list[str]) -> str:
    pool = _pools.get(asyncio.get_running_loop())
    if pool is not None:
        payload, lines, capacity = await asyncio.to_thread(_encode, before, after)
        rows = await pool.submit(owner, payload, capacity)
        if rows is not None:
            return "".join(row if row.startswith(("--- ", "+++ ", "@@ ")) else row[0] + lines[int(row[1:])]
                           for row in rows)
    return "".join(await asyncio.to_thread(snapshot_worker.diff, before, after))

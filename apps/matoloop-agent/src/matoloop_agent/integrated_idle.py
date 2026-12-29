"""Process checks and idle shutdown for single-UID Linux workers."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from .connection import MatoLoopAgent


def other_processes(proc: Path = Path("/proc")) -> Iterator[Path]:
    # Detached jobs may have neither our parent PID nor our process group.
    own_pid = str(os.getpid())
    return (path for path in proc.iterdir() if path.name.isdecimal() and path.name != own_pid)


def live_uid(path: Path) -> int | None:
    # Directory ownership changes for non-dumpable processes. Use the real UID.
    with suppress(FileNotFoundError, ProcessLookupError), (path / "status").open("rb") as status:
        for line in status:
            if line.startswith(b"State:\tZ"):
                break
            if line.startswith(b"Uid:"):
                return int(line.split()[1])
    return None


def _other_user_processes(proc: Path = Path("/proc")) -> bool:
    uid = os.getuid()
    try:
        return any(live_uid(path) == uid for path in other_processes(proc))
    except OSError:
        # If we cannot rule out a live process, leave the worker running.
        return True


async def _watch_idle(agent: MatoLoopAgent, worker: asyncio.Task, reader: asyncio.StreamReader):
    seconds = 0
    delay: float | None = None
    while True:
        try:
            async with asyncio.timeout(delay):
                if reader.at_eof():
                    # Retain the last complete policy without spinning at EOF.
                    await asyncio.Future()
                line = await reader.readline()
        except TimeoutError:
            # Work may have completed since we scheduled the deadline. Never yield
            # between the final admission check and cancelling the connection loop.
            if monotonic() - agent.activity.last_active >= seconds:
                if agent.is_busy or _other_user_processes():
                    delay = 2
                    continue
                worker.cancel()
                return
        except (OSError, ValueError):
            # A broken policy channel must not cancel a running request.
            return
        else:
            if line.endswith(b"\n") and len(line) <= 20 and line[:-1].isdigit():
                updated = int(line)
                if not seconds and updated:
                    agent.activity.last_active = monotonic()
                seconds = updated
        delay = agent.activity.last_active + seconds - monotonic() if seconds else None


async def run_until_idle(
    agent: MatoLoopAgent, reload_key: Callable[[], Awaitable[str]], pipe: BinaryIO
) -> None:
    reader = asyncio.StreamReader()
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), pipe
    )
    try:
        async with asyncio.TaskGroup() as group:
            worker = group.create_task(agent.run_forever(reload_key))
            monitor = group.create_task(_watch_idle(agent, worker, reader))
            worker.add_done_callback(lambda _: monitor.cancel())
    finally:
        transport.close()

"""Coordinate idle waits in the active agent loop without owning the work itself."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from uuid import UUID

from mato_loop_backend.agent import wakeups
from mato_loop_backend.agent.run_support import _publish_run_phase
from mato_loop_backend.agent.subagents import has_children, pending_child_tasks

if TYPE_CHECKING:
    from mato_loop_backend.agent.runtime import AgentRuntime


def keeps_run_open(run_id: UUID) -> bool:
    # Detached shells can wake a waiting run, but never keep it alive on their own.
    return has_children(run_id) or wakeups.pending(run_id) is not None


async def wait_for_work(runtime: type[AgentRuntime], run_id: UUID, shell_ready: asyncio.Future[None] | None = None) -> bool:
    """Resume on new work. Finish if only a cancelled timer remains."""
    children = has_children(run_id)
    await _publish_run_phase(
        run_id, "processing_tool", tool="task" if children else "schedule_wakeup",
        activityLabel="Subagenten arbeiten" if children else "Agent wartet",
    )
    wakeup = runtime._continuation_wakeups.setdefault(run_id, asyncio.Event())
    while True:
        # Producers record state before signaling. Recheck it without yielding after clearing.
        wakeup.clear()
        if run_id in runtime._pending_continuations or (shell_ready is not None and shell_ready.done()):
            return True
        pending = pending_child_tasks(runtime, run_id)
        if pending is None:
            return True
        timer = wakeups.pending(run_id)
        if timer and timer.action == "cancel" and not pending and run_id not in runtime._continuations:
            runtime._cancellable_runs.discard(run_id)
            await _publish_run_phase(run_id, "finalizing")
            return False
        timeout = timer.remaining() if timer and timer.action != "cancel" else None
        if timeout == 0 or (not pending and timeout is None):
            return True
        signal = asyncio.create_task(wakeup.wait())
        try:
            sources: list[asyncio.Future[None]] = [*pending, signal]
            if shell_ready is not None:
                sources.append(shell_ready)
            await asyncio.wait(sources, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            signal.cancel()
            await asyncio.gather(signal, return_exceptions=True)

"""One deadline per live chat run. Only the existing agent loop drives model calls."""

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from mato_loop_backend.events import run_events

# Some profiles have no tool-call cap. Never run an unbounded unattended loop.
MAX_WAKEUPS = 12


@dataclass
class Wakeup:
    id: UUID
    deadline: float
    action: Literal["resume", "cancel"] | None = None

    def remaining(self) -> float:
        return 0 if self.action else max(0, self.deadline - time.monotonic())

    async def advance(self, run_id: UUID, fired: int) -> tuple[int, str]:
        if self.remaining():
            return fired, "A wakeup is pending. Use schedule_wakeup(stop=true) if no longer needed."
        await clear(run_id)
        if self.action == "cancel":
            return fired, "The user cancelled the wakeup. Do not retry it."
        # Never promote the model-written reason to host instructions.
        return fired + 1, f"Scheduled wakeup {self.id} fired. Continue only if still relevant. No new authorization."


_pending: dict[UUID, Wakeup] = {}


def pending(run_id: UUID) -> Wakeup | None:
    return _pending.get(run_id)


async def _publish(run_id: UUID, payload: dict | None) -> None:
    await run_events.publish(run_id, {"type": "run.wakeup", "runId": str(run_id), "wakeup": payload})


async def schedule(run_id: UUID, delay_seconds: int | None, reason: str | None) -> dict:
    if delay_seconds is None:
        await clear(run_id)
        return {"wakeup": None}
    timer = Wakeup(uuid4(), time.monotonic() + delay_seconds)
    _pending[run_id] = timer
    due = datetime.now(UTC) + timedelta(seconds=delay_seconds)
    payload = {"id": str(timer.id), "dueAt": due.isoformat(), "reason": reason}
    await _publish(run_id, payload)
    return {"wakeup": payload}


async def clear(run_id: UUID) -> None:
    timer = _pending.pop(run_id, None)
    if timer and not timer.action:
        await _publish(run_id, None)


async def control(run_id: UUID, wakeup_id: UUID, action: Literal["resume", "cancel"]) -> bool:
    from mato_loop_backend.agent.runtime import AgentRuntime

    timer = pending(run_id)
    if not timer or timer.id != wakeup_id or timer.action:
        return False
    # Do not submit a direct message: that would supersede pending child approvals.
    timer.action = action
    if signal := AgentRuntime._continuation_wakeups.get(run_id):
        signal.set()
    await _publish(run_id, None)
    return True

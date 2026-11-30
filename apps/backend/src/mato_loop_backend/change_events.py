"""Owner-scoped invalidation hints; REST remains the source of truth."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any
from uuid import UUID

Change = tuple[str, UUID | None]
SummaryMap = dict[str, dict[str, Any] | None]
SUMMARY_RESOURCES = frozenset({"sessions", "messages", "session_read", "project_summaries"})
PROJECT_RESOURCES = frozenset({"project_summaries", "coding_plans", "coding_executions", "coding_files", "coding_models"})
ChangeSummaries = tuple[SummaryMap, SummaryMap]


class ChangeBatch(frozenset[Change]):
    _projection: asyncio.Task[ChangeSummaries] | None = None

    async def project(self, load: Callable[[], Coroutine[Any, Any, ChangeSummaries]]) -> ChangeSummaries:
        if self._projection is None:
            self._projection = asyncio.create_task(load())
        return await asyncio.shield(self._projection)


class ChangeEventBroker:
    def __init__(self, *, coalesce_seconds: float = 0) -> None:
        self._subscribers: dict[UUID, set[asyncio.Queue[ChangeBatch]]] = defaultdict(set)
        self._coalesce_seconds = coalesce_seconds
        self._pending: dict[UUID, set[Change]] = {}
        self._timers: dict[UUID, asyncio.TimerHandle] = {}

    @staticmethod
    def _merge(pending: set[Change], changes: set[Change] | ChangeBatch) -> set[Change]:
        pending.update(changes)
        return {("all", None)} if len(pending) > 128 or ("all", None) in pending else pending

    def publish(self, user_id: UUID | None, changes: set[Change]) -> None:
        owners = (user_id,) if user_id is not None else tuple(self._subscribers)
        for owner in owners:
            if owner not in self._subscribers:
                continue
            self._pending[owner] = self._merge(self._pending.get(owner, set()), changes)
            if self._coalesce_seconds and all(resource in SUMMARY_RESOURCES for resource, _ in self._pending[owner]):
                if owner not in self._timers:
                    self._timers[owner] = asyncio.get_running_loop().call_later(self._coalesce_seconds, self._flush, owner)
            else:
                self._flush(owner)

    def _flush(self, owner: UUID) -> None:
        timer = self._timers.pop(owner, None)
        if timer is not None:
            timer.cancel()
        batch = ChangeBatch(self._pending.pop(owner, ()))
        for queue in self._subscribers.get(owner, ()):
            if queue.empty():
                queue.put_nowait(batch)
            else:
                pending = self._merge(set(queue.get_nowait()), batch)
                queue.put_nowait(batch if pending == batch else ChangeBatch(pending))

    async def subscribe(self, user_id: UUID) -> AsyncIterator[ChangeBatch]:
        queue: asyncio.Queue[ChangeBatch] = asyncio.Queue(maxsize=1)
        self._subscribers[user_id].add(queue)
        try:
            # Subscribe before reconciliation so concurrent commits cannot fall into a gap.
            yield ChangeBatch({("all", None)})
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ChangeBatch()
        finally:
            self._subscribers[user_id].discard(queue)
            if not self._subscribers[user_id]:
                self._subscribers.pop(user_id, None)
                self._flush(user_id)


# shortcut: delivery is process-local like run streaming; share events before supporting multiple workers.
change_events = ChangeEventBroker(coalesce_seconds=0.1)

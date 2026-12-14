"""Owner-scoped invalidation hints; REST remains the source of truth."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

Change = tuple[str, UUID | None]
SummaryMap = dict[str, dict[str, Any] | None]
SUMMARY_RESOURCES = frozenset({"sessions", "messages", "message_insert", "session_read", "project_summaries"})
PROJECT_RESOURCES = frozenset({"project_summaries", "coding_plans", "coding_executions", "coding_files", "coding_models"})
ChangeSummaries = tuple[SummaryMap, SummaryMap]
MAX_BATCH_CHANGES = 128
_FULL_REFRESH = frozenset({("all", None)})


class ChangeBatch(frozenset[Change]):
    _projection: asyncio.Task[ChangeSummaries] | None = None
    _projection_readers = 0

    def acquire_projection(self, load: Callable[[], Coroutine[Any, Any, ChangeSummaries]]) -> asyncio.Task[ChangeSummaries]:
        if self._projection is None or (not self._projection_readers and self._projection.cancelled()):
            self._projection = asyncio.create_task(load())
        self._projection_readers += 1
        return self._projection

    def release_projection(self, task: asyncio.Task[ChangeSummaries]) -> bool:
        """Cancel a pending task only when its last reader leaves; that reader drains it."""
        assert self._projection is task and self._projection_readers > 0
        self._projection_readers -= 1
        return not self._projection_readers and not task.done() and task.cancel()


@dataclass(frozen=True, slots=True)
class ChangeDelivery:
    changes: ChangeBatch
    cursor: str


class _OwnerStream:
    def __init__(self, replay_size: int) -> None:
        # Unique per owner and process lifetime (including eviction/recreation).
        self.epoch = uuid4().hex
        self.revision = 0
        self.history: deque[frozenset[Change]] = deque(maxlen=replay_size)
        self.live_batch: ChangeBatch | None = None
        self.updated = asyncio.Event()
        self.subscribers = 0
        self.is_admin = False

    def delivery(self, changes: ChangeBatch, revision: int) -> ChangeDelivery:
        return ChangeDelivery(changes, f"{self.epoch}:{revision}")

    def parse(self, cursor: str | None) -> int | None:
        if cursor is None:
            return None
        epoch, _, value = cursor.partition(":")
        if epoch != self.epoch or not (value.isascii() and value.isdecimal() and len(value) <= 20):
            return None
        revision = int(value)
        if self.revision - len(self.history) <= revision <= self.revision:
            return revision
        return None


class ChangeEventBroker:
    def __init__(self, *, coalesce_seconds: float = 0, replay_size: int = 128, idle_owners: int = 128) -> None:
        self._owners: dict[UUID, _OwnerStream] = {}
        self._idle: OrderedDict[UUID, None] = OrderedDict()
        self._coalesce_seconds = coalesce_seconds
        self._replay_size = replay_size
        self._idle_owners = idle_owners
        self._pending: dict[UUID, set[Change]] = {}
        self._timers: dict[UUID, asyncio.TimerHandle] = {}

    def publish(self, user_id: UUID | None, changes: set[Change], *, admin_only: bool = False) -> None:
        if not changes:
            return
        owners = (user_id,) if user_id is not None else tuple(self._owners)
        for owner in owners:
            state = self._owners.get(owner)
            if state is None or (admin_only and not state.is_admin):
                continue
            pending = self._pending.get(owner, set())
            pending.update(changes)
            if ("all", None) in pending:
                pending = set(_FULL_REFRESH)
            self._pending[owner] = pending
            if (self._coalesce_seconds and len(pending) < MAX_BATCH_CHANGES
                    and all(resource in SUMMARY_RESOURCES for resource, _ in pending)):
                if owner not in self._timers:
                    self._timers[owner] = asyncio.get_running_loop().call_later(self._coalesce_seconds, self._flush, owner)
            else:
                self._flush(owner)

    def _flush(self, owner: UUID) -> None:
        timer = self._timers.pop(owner, None)
        if timer is not None:
            timer.cancel()
        changes = self._pending.pop(owner, None)
        state = self._owners[owner]
        if not changes:
            return
        while changes:
            batch = frozenset(changes.pop() for _ in range(min(len(changes), MAX_BATCH_CHANGES)))
            state.history.append(batch)
            state.revision += 1
            state.live_batch = ChangeBatch(batch) if state.subscribers else None
        state.updated.set()
        state.updated = asyncio.Event()

    async def subscribe(
        self, user_id: UUID, cursor: str | None = None, *, is_admin: bool = False,
    ) -> AsyncIterator[ChangeDelivery]:
        state = self._owners.get(user_id)
        if state is None:
            state = self._owners[user_id] = _OwnerStream(self._replay_size)
        state.is_admin = is_admin
        self._idle.pop(user_id, None)
        state.subscribers += 1
        try:
            revision = state.parse(cursor)
            # Register before initial reconciliation so commits can't fall into a gap.
            if revision is None:
                revision = state.revision
                yield state.delivery(ChangeBatch(_FULL_REFRESH), revision)
            elif revision == state.revision:
                yield state.delivery(ChangeBatch(), revision)
            while True:
                first = state.revision - len(state.history)
                if revision < first:
                    revision = state.revision
                    yield state.delivery(ChangeBatch(_FULL_REFRESH), revision)
                elif revision < state.revision:
                    # Merge covered revisions without inventing a broad invalidation. An
                    # actual `all` already covers all preceding changes in the range.
                    if revision + 1 == state.revision and state.live_batch is not None:
                        revision += 1
                        yield state.delivery(state.live_batch, revision)
                        continue
                    merged: set[Change] = set()
                    while revision < state.revision:
                        changes = state.history[revision - first]
                        if merged and len(merged | changes) > MAX_BATCH_CHANGES:
                            break
                        merged.update(changes)
                        revision += 1
                        if changes == _FULL_REFRESH:
                            merged = set(_FULL_REFRESH)
                            break
                    yield state.delivery(ChangeBatch(merged), revision)
                else:
                    try:
                        await asyncio.wait_for(state.updated.wait(), timeout=15)
                    except TimeoutError:
                        yield state.delivery(ChangeBatch(), revision)
        finally:
            state.subscribers -= 1
            if not state.subscribers:
                state.live_batch = None
                self._idle[user_id] = None
                while len(self._idle) > self._idle_owners:
                    evicted, _ = self._idle.popitem(last=False)
                    self._flush(evicted)
                    del self._owners[evicted]


# This acceleration layer is process-local, not a durable or multi-worker event bus.
change_events = ChangeEventBroker(coalesce_seconds=0.1)

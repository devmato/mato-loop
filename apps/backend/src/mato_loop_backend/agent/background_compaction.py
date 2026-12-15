import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from uuid import UUID

from mato_loop_backend.agent.projection import SummaryResult
from mato_loop_backend.change_events import change_events

Scope = tuple[UUID, UUID]  # owner, session


@dataclass(frozen=True, slots=True)
class CompactionPreview:
    content: str
    ready: bool


@dataclass(slots=True)
class CompactionDraft:
    boundary: int
    fingerprint: str
    task: asyncio.Task[SummaryResult]
    expiry: asyncio.TimerHandle
    content: str = ""

    def preview(self) -> CompactionPreview | None:
        if not self.task.done():
            return CompactionPreview(self.content, False)
        if self.task.cancelled() or self.task.exception():
            return None
        # Use the final, merged result even when the prefix path emitted no deltas.
        result = self.task.result()
        if result.is_fallback or not result.content.strip():
            return None
        return CompactionPreview(result.content, True)


class BackgroundCompactions:
    def __init__(self) -> None:
        self.enabled = True
        self.drafts: dict[Scope, CompactionDraft] = {}
        self._tasks: set[asyncio.Task] = set()

    def previews(self, user_id: UUID, session_id: UUID | None) -> dict[UUID, CompactionPreview | None]:
        if session_id is not None:
            draft = self.drafts.get((user_id, session_id))
            return {session_id: draft.preview() if draft else None}
        return {session: preview for (owner, session), draft in self.drafts.items()
                if owner == user_id and (preview := draft.preview()) is not None}

    def _notify(self, scope: Scope) -> None:
        change_events.publish(scope[0], {("background_compaction", scope[1])})

    def update(self, scope: Scope, worker: asyncio.Task | None, text: str) -> None:
        draft = self.drafts.get(scope)
        if draft and draft.task is worker and draft.content != text:
            draft.content = text
            self._notify(scope)

    def start(self, scope: Scope, boundary: int, fingerprint: str, summarize: Callable[[], Coroutine]) -> None:
        if not self.enabled or scope in self.drafts:
            return
        task = asyncio.create_task(summarize())
        self._tasks.add(task)
        expiry = asyncio.get_running_loop().call_later(300, self.discard, scope)
        self.drafts[scope] = CompactionDraft(boundary, fingerprint, task, expiry)

        def finished(done: asyncio.Task) -> None:
            self._tasks.discard(done)
            if not done.cancelled() and (error := done.exception()):
                logging.getLogger(__name__).info("Background compaction unavailable: %s", type(error).__name__)
            draft = self.drafts.get(scope)
            if draft and draft.task is done:
                draft.content = ""
                self._notify(scope)

        task.add_done_callback(finished)
        self._notify(scope)

    def discard(self, scope: Scope) -> None:
        if draft := self.drafts.pop(scope, None):
            draft.expiry.cancel()
            draft.task.cancel()
            self._notify(scope)

    async def take(self, scope: Scope, draft: CompactionDraft, fingerprint: str | None) -> SummaryResult | None:
        task = draft.task
        if draft.fingerprint == fingerprint:
            await asyncio.wait((task,))  # Caller cancellation must not cancel the shared task.
        if self.drafts.get(scope) is draft:
            self.discard(scope)
            if draft.fingerprint == fingerprint and not task.cancelled() and not task.exception():
                return task.result()
        return None

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            for scope in tuple(self.drafts):
                self.discard(scope)

    async def shutdown(self) -> None:
        self.set_enabled(False)
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.enabled = True


background_compactions = BackgroundCompactions()

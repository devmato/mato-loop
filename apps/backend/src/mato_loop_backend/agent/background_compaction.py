from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from mato_loop_backend.agent.projection import CompactionError, SummaryResult
from mato_loop_backend.change_events import change_events
from mato_loop_backend.models import Message
from mato_loop_backend.settings.models import ModelConfig

Scope = tuple[UUID, UUID]  # owner, session
MAX_FAILURES = 2
CACHE_LIFETIME_SECONDS = 300  # Scheduling heuristic, not a provider guarantee or draft TTL.
CACHE_MARGIN_SECONDS = 30


def preparation_skip(records: list[Message], model: ModelConfig, checkpoint_at: datetime | None,
                     estimated: int, trigger: int) -> str | None:
    """Use the first prompt of this cycle for the lead and the latest response for cache age."""
    if estimated < trigger - min(60_000, trigger // 2):
        return "below-lead"
    first = 0
    anchor = None
    for record in records:
        if record.role != "assistant" or not record.created_at or (checkpoint_at and record.created_at <= checkpoint_at):
            continue
        data = record.provider_data or {}
        performance = data.get("_matoloop", {}).get("performance", {})
        tokens = (data.get("usage") or {}).get("input_tokens") or performance.get("estimatedInputTokens")
        if not isinstance(tokens, int) or tokens <= 0:
            continue
        first = first or tokens
        anchor = record.created_at, performance
    if not anchor:
        return "no-response"
    if estimated < trigger - min(60_000, max(0, trigger - first) // 2):
        return "below-lead"
    created, performance = anchor
    if performance.get("modelId") != model.model_id or performance.get("providerId") != str(model.provider_id):
        return "model-changed"
    if (datetime.now(UTC) - created).total_seconds() > CACHE_LIFETIME_SECONDS - CACHE_MARGIN_SECONDS:
        return "cold-cache"
    return None


@dataclass(frozen=True, slots=True)
class CompactionPreview:
    content: str
    ready: bool


@dataclass(slots=True)
class CompactionDraft:
    first_id: UUID
    keep_id: UUID
    checkpoint_id: UUID | None
    history_digest: str
    skill_ids: set[UUID]
    failures: int = 0
    task: asyncio.Task[SummaryResult] | None = None
    result: SummaryResult | None = None
    content: str = ""
    failure_reason: str | None = None
    reserve: CompactionDraft | None = None

    def preview(self) -> CompactionPreview | None:
        if self.task is not None:
            return CompactionPreview(self.content, False)
        if self.result:
            return CompactionPreview(self.result.content, True)
        return self.reserve.preview() if self.reserve else None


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
        if draft and worker is not None and draft.task is worker and draft.content != text:
            draft.content = text
            self._notify(scope)

    def start(self, scope: Scope, draft: CompactionDraft, summarize: Callable[[], Coroutine],
              *, replacing: CompactionDraft | None = None) -> bool:
        if not self.enabled or self.drafts.get(scope) is not replacing:
            return False
        if replacing:
            if replacing.task is not None:
                return False
            # Keep at most one completed result while a refresh runs or fails.
            draft.reserve = replacing if replacing.result else replacing.reserve
            draft.failures = replacing.failures
        task = asyncio.create_task(summarize())
        self._tasks.add(task)
        draft.task = task
        self.drafts[scope] = draft

        def finished(done: asyncio.Task) -> None:
            self._tasks.discard(done)
            error = None if done.cancelled() else done.exception()
            if error:
                logging.getLogger(__name__).info("Background compaction unavailable: %s", type(error).__name__)
            draft = self.drafts.get(scope)
            if draft and draft.task is done:
                # Never retain worker context or exception tracebacks for the life of a chat.
                draft.task = None
                draft.content = ""
                result = done.result() if not done.cancelled() and not error else None
                if result and not result.is_fallback and result.content.strip():
                    draft.result = result
                    draft.reserve = None
                else:
                    draft.failures += 1
                    if done.cancelled():
                        draft.failure_reason = "cancelled"
                    elif isinstance(error, CompactionError):
                        draft.failure_reason = error.reason
                    else:
                        draft.failure_reason = type(error).__name__ if error else "invalid-result"
                self._notify(scope)

        task.add_done_callback(finished)
        self._notify(scope)
        return True

    def discard(self, scope: Scope, *, invalid: CompactionDraft | None = None) -> None:
        """Drop a single invalid candidate, or the whole cycle after a commit or shutdown."""
        current = self.drafts.get(scope)
        if not current:
            return
        if invalid and invalid is not current:
            if invalid is not current.reserve:
                return
            current.reserve = None
        else:
            if current.task is not None:
                current.task.cancel()
            if invalid and current.reserve:
                self.drafts[scope] = current.reserve
            else:
                del self.drafts[scope]
        self._notify(scope)

    def discard_sessions(self, session_ids: set[UUID]) -> None:
        for scope in tuple(self.drafts):
            if scope[1] in session_ids:
                self.discard(scope)

    async def wait(self, scope: Scope, draft: CompactionDraft, metrics: dict[str, int | str]) -> SummaryResult | None:
        metrics["backgroundWaitMs"] = 0
        if draft.task is not None:
            started = time.monotonic()
            await asyncio.wait((draft.task,))  # Caller cancellation must not cancel the shared task.
            metrics["backgroundWaitMs"] = round((time.monotonic() - started) * 1000)
        current = self.drafts.get(scope)
        if current is not draft and (not current or current.reserve is not draft):
            metrics["backgroundDiscardReason"] = "invalidated"
            return None
        if not draft.result:
            metrics["backgroundDiscardReason"] = draft.failure_reason or "invalid-result"
        return draft.result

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

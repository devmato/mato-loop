"""Summarize completed speech without writing an agent or chat checkpoint."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from itertools import islice

from mato_loop_backend.agent import summarization
from mato_loop_backend.agent.context import input_limits
from mato_loop_backend.agent.projection import CompactionError, estimate_tokens
from mato_loop_backend.agent.run_support import _provider_for_model
from mato_loop_backend.providers.settings_service import available_model
from mato_loop_backend.settings import (
    AgentRuntimeSettings,
    ModelCapability,
    SettingsStore,
    effective_model_pseudonymization,
    load_effective_ai,
)
from mato_loop_backend.voice import controller

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SpeechCompaction:
    checkpoint: controller.Checkpoint = field(default_factory=controller.Checkpoint, repr=False)
    task: asyncio.Task | None = field(default=None, repr=False)
    retry_at: float = 0
    trigger: int = controller.HISTORY_BUDGET
    keep: int = 8

    def configure(self, model, settings: AgentRuntimeSettings) -> None:
        # Reserve space for live state, tools and audio. A large working model
        # should not turn every low-latency voice request into a long replay.
        _, trigger = input_limits(model, settings)
        self.trigger = min(controller.HISTORY_BUDGET, int(trigger * model.characters_per_token / 2))
        self.keep = max(8, settings.protected_recent_turns)

    def schedule(self, live, factory) -> None:
        if (self.task or live.phase in {'closing', 'ended'} or time.monotonic() < self.retry_at
                or len(live.history) < self.keep + 4):
            return
        if (len(live.history) < controller.HISTORY_LIMIT * .8
                and sum(len(u) + len(a) for u, a in live.history) < self.trigger):
            return
        self.task = asyncio.create_task(self._prepare(live, factory))

    def reset(self, *, switch: bool) -> None:
        if self.task:
            self.task.cancel()
            self.task = None
        self.retry_at = 0
        self.checkpoint = (self.checkpoint._replace(originals=(), incomplete=True)
                           if switch and self.checkpoint.summary else controller.Checkpoint())

    async def _prepare(self, live, factory) -> None:
        session_id, history, previous = live.session_id, live.history, self.checkpoint
        try:
            async with factory() as db:
                ai = await load_effective_ai(db, live.user_id)
                settings = await SettingsStore.load(db, AgentRuntimeSettings)
            # Native audio is not a chat completion target. Never use the
            # working session's model as an implicit transcript destination.
            target_id = ai.compaction_model_id or live.chat_model_id
            model = available_model(ai, target_id, ModelCapability.CHAT)
            provider = _provider_for_model(ai, model) if model else None
            if not ai._background_compaction_enabled or not provider or provider.adapter_type == 'adaptive':
                raise CompactionError('model-unavailable')
            capacity, _ = input_limits(model, settings)
            budget = max(0, capacity - 1024)
            source = {'previousSummary': previous.summary, 'dialogue': []}
            cost = estimate_tokens(source, model.characters_per_token)
            originals = []
            prefix = []
            for pair in list(history)[:-self.keep]:
                if isinstance(pair, (controller.Dialogue, controller.Inherited)) and controller.safe_pair(pair):
                    # Preserve a still resumable question until its reply drains.
                    if not pair.assistant and any(r and r.dialogue is pair for r in (
                            live.reading, live.held_reading, live.paused_reading)):
                        break
                    entry = pair._asdict()
                    if isinstance(pair, controller.Dialogue):
                        entry['turn'] = previous.through + len(originals) + 1
                    cost += estimate_tokens(entry, model.characters_per_token) + 1
                    if cost > budget:
                        break
                    if isinstance(pair, controller.Dialogue):
                        originals.append(pair)
                    source['dialogue'].append(entry)
                prefix.append(pair)
            if not prefix:
                raise CompactionError('no-boundary')
            summary = previous.summary
            if source['dialogue']:
                result = await summarization.summarize(
                    json.dumps(source, ensure_ascii=False, separators=(',', ':')), min(1024, max(256, budget // 3)),
                    ai_settings=ai, active_model=model, runtime_settings=settings,
                    user_id=live.user_id, session_id=session_id, background=True,
                    pseudonymization_enabled=live.pseudonymize or effective_model_pseudonymization(provider, model),
                )
                summary = result.content
                if (result.is_fallback or result.model_config_id != target_id or not summary or len(summary) > 8_000
                        or controller.protected(summary) or controller._MARKER_PREFIX in summary):
                    raise CompactionError('invalid-summary')
            # No await between checking the exact immutable prefix and installing
            # it. New speech can append during generation without being covered.
            if (self.task is not asyncio.current_task() or live.session_id != session_id or history is not live.history
                    or previous is not self.checkpoint or live.phase in {'closing', 'ended'}
                    or len(history) < len(prefix) or any(a is not b for a, b in zip(prefix, islice(history, len(prefix)), strict=True))):
                return
            archive = previous.originals + tuple(originals)
            self.checkpoint = controller.Checkpoint(
                summary, previous.through + len(originals), archive[-controller.HISTORY_LIMIT:],
                previous.incomplete or len(archive) > controller.HISTORY_LIMIT,
            )
            for _ in prefix:
                history.popleft()
            live.diagnostic('voice.compacted', exchanges=len(originals), retained=len(history))
        except Exception as exc:
            if self.task is asyncio.current_task():
                self.retry_at = time.monotonic() + 60
                reason = exc.reason if isinstance(exc, CompactionError) else type(exc).__name__
                live.diagnostic('voice.compaction_skipped', reason=reason)
                if not isinstance(exc, CompactionError):
                    logger.warning('Speech compaction unavailable: exception=%s', type(exc).__name__)
        finally:
            if self.task is asyncio.current_task():
                self.task = None

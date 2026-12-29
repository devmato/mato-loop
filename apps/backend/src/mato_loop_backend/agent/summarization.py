from __future__ import annotations

import math
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    CompactionError,
    SummaryResult,
    valid_compaction_summary,
)
from mato_loop_backend.agent.run_support import _OUTPUT_LIMIT_REASONS, _provider_for_model, logger
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.output_budget import (
    model_input_capacity,
    output_token_limit,
    raw_input_budget,
)
from mato_loop_backend.providers.reasoning import configured_reasoning_profile
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings
from mato_loop_backend.settings.models import ModelConfig, ReasoningEffort

_SHRINK_STEPS = (0.85, 0.7, 0.5, 0.35)
_SUMMARY_RESERVE = 16_000
_REMINDER = (
    "Return the complete summary as text with every requested heading and its contents. Do not call tools. "
    "Use one short bullet per section. Combine repeated work into a single outcome and omit routine details."
)


async def summarize(
    source: str | Callable[[int], str],
    output_tokens: int,
    *,
    ai_settings: AiSettings,
    active_model: ModelConfig,
    runtime_settings: AgentRuntimeSettings,
    user_id: UUID | None = None,
    session_id: UUID | None = None,
    run_id: UUID | None = None,
    on_update: Callable[[str, bool], Awaitable[None]] | None = None,
    pseudonymization_enabled: bool | None = None,
    prefix: list[dict] | None = None,
    request_options: dict[str, Any] | None = None,
    token_ratio: float = 1.0,
    background: bool = False,
    diagnostics: bool = False,
) -> SummaryResult:
    """Use the chat transport's timeouts and transient retries for both drafts and required summaries."""
    candidates = [m for m in ai_settings.models if m.id == ai_settings.compaction_model_id and m.id != active_model.id]
    candidates.append(active_model)
    attempts = 0
    failure = "model-unavailable"
    safety = runtime_settings.safety_reserve_tokens
    parts: list[str] = []

    async def reset(*_args: Any) -> None:
        parts.clear()
        if on_update:
            await on_update("", False)

    async def on_delta(text: str) -> None:
        parts.append(text)
        if on_update:
            await on_update("".join(parts), False)

    async with AsyncSessionFactory() as db:
        for model in candidates:
            provider = _provider_for_model(ai_settings, model)
            if provider is None:
                continue
            # Only the original destination can reuse the chat's tools, replay state and protected prefix.
            use_prefix = bool(prefix and request_options and model.id == active_model.id)
            limit = min(output_tokens, output_token_limit(model) or 32_000)
            # Leave room for the handoff without crowding out the history on small models.
            reserve = min(limit, _SUMMARY_RESERVE, max(2_048, (model.context_window_tokens - safety) // 2))
            capacity = raw_input_budget(model_input_capacity(model, reserve, safety))
            target = max(0, int((capacity - 1_024) * model.characters_per_token))
            steps = iter(_SHRINK_STEPS)
            original_size = None
            reminder = False
            excerpt = None
            while attempts < runtime_settings.max_compaction_requests:
                if use_prefix:
                    options = dict(request_options or {})
                else:
                    if excerpt is None:
                        excerpt = source(target) if callable(source) else source
                    profile = configured_reasoning_profile(model)
                    options = dict(
                        provider=provider, model=model, tools=[], pseudonymization_enabled=pseudonymization_enabled,
                        timeout=runtime_settings.request_timeout_seconds,
                        reasoning_effort=ReasoningEffort.NONE if profile and ReasoningEffort.NONE in profile.options else None,
                    )
                options["messages"] = ContextManager.summary_messages(prefix if use_prefix else None, excerpt, _REMINDER if reminder else None)
                await reset()
                attempts += 1
                started = time.monotonic()
                outcome = "cancelled"
                usage = {}
                try:
                    if use_prefix and token_ratio != 1.0:
                        prepared = await ProviderService.prepare_request(**options)
                        options = {"prepared_request": prepared,
                                   "estimated_input_tokens": math.ceil(prepared.estimated_input_tokens * token_ratio)}
                    result = await ProviderService.complete(
                        db, **options, max_output_tokens=limit,
                        # Refit a tight prefix before dispatch. The fitted transcript may still
                        # need the space for the protected checkpoint and latest exchange.
                        reserved_output_tokens=reserve if use_prefix else min(256, limit), safety_reserve_tokens=safety,
                        usage_context=UsageContext(user_id, "compaction", session_id, run_id) if user_id else None,
                        on_delta=on_delta, on_retry=reset,
                    )
                except Exception as exc:
                    outcome = exc.public_code if isinstance(exc, ProviderError) else type(exc).__name__
                    failure = outcome
                    await db.rollback()
                    if not isinstance(exc, ProviderError) or exc.code != "agent.contextWindowExceeded":
                        break
                    if use_prefix:
                        use_prefix = False
                        continue
                    if not callable(source) or not excerpt:
                        break
                    # Refit the original history, never truncate the checkpoint or repeat an identical rejection.
                    original_size = original_size or len(excerpt)
                    for share in steps:
                        smaller = source(int(original_size * share))
                        if len(smaller) < len(excerpt):
                            excerpt = smaller
                            break
                    else:
                        break
                else:
                    usage = result.usage
                    content = result.content.strip()
                    if result.finish_reason in _OUTPUT_LIMIT_REASONS:
                        # A format reminder or another model would resend the entire history.
                        outcome = "output-limit"
                        raise CompactionError(outcome)
                    if not result.tool_calls and valid_compaction_summary(content):
                        outcome = "completed"
                        if on_update:
                            await on_update(content, False)
                        return SummaryResult(content, model.id, used_prefix=use_prefix,
                                             cached_input_tokens=result.usage.get("cached_input_tokens"))
                    failure = outcome = "tool-call" if result.tool_calls else "invalid-format" if content else "empty"
                    if reminder:
                        raise CompactionError(failure)
                    reminder = True
                finally:
                    duration = round((time.monotonic() - started) * 1000)
                    logger.info("Compaction session=%s model=%s background=%s attempt=%s outcome=%s durationMs=%s",
                                session_id, model.id, background, attempts, outcome, duration)
                    if diagnostics and user_id:
                        schedule_diagnostic_event(user_id, "context.compaction.attempt", component="agent",
                                                  session_id=session_id, run_id=run_id, payload={
                            "modelId": model.model_id, "background": background, "attempt": attempts,
                            "prefix": excerpt is None, "outcome": outcome, "durationMs": duration,
                            "receivedCharacters": sum(map(len, parts)),
                            "inputTokens": usage.get("input_tokens"), "cachedInputTokens": usage.get("cached_input_tokens"),
                            "outputTokens": usage.get("output_tokens"), "reasoningTokens": usage.get("reasoning_tokens"),
                        })
    raise CompactionError(failure)

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Collection
from typing import Any
from uuid import UUID

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    CompactionError,
    SummaryResult,
    valid_compaction_summary,
)
from mato_loop_backend.agent.run_support import _OUTPUT_LIMIT_REASONS, _provider_for_model, logger
from mato_loop_backend.agent.session_secrets import session_secrets
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.models import ChatSession
from mato_loop_backend.providers.base import ProviderError, ProviderTurnState
from mato_loop_backend.providers.output_budget import (
    model_input_capacity,
    output_token_limit,
    raw_input_budget,
)
from mato_loop_backend.providers.reasoning import configured_reasoning_profile
from mato_loop_backend.providers.service import PreparedRequest, ProviderService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings
from mato_loop_backend.settings.models import ModelConfig, ReasoningEffort
from mato_loop_backend.tools.secrets import available_secret_references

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
    prefixes: tuple[Callable[[str | None], PreparedRequest], ...] = (),
    live_refs: frozenset[str] = frozenset(),
    run_reference_ids: Collection[UUID] = (),
    count_prefix: Callable[..., Awaitable[int | None]] | None = None,
    turn_state: ProviderTurnState | None = None,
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
    redactions = ContextManager.summary_redactions(live_refs)

    async def reset(*_args: Any) -> None:
        parts.clear()
        if on_update:
            await on_update("", False)

    async def on_delta(text: str) -> None:
        parts.append(text)
        if on_update:
            preview = redactions.sub("[Redacted]", "".join(parts))
            # A delta can split the longest handle (session label plus UUID) anywhere.
            if live_refs or "-secret:" in preview.lower():
                preview = re.sub(r"[a-zA-Z0-9:-]{1,51}\Z", "", preview)
            await on_update(preview, False)

    async with AsyncSessionFactory() as db:
        async def check_references() -> None:
            # The worker may outlive its run. A receipt proves delivery, not continued access.
            refs = prepared.reused_refs
            current = set()
            if session_id and user_id:
                if any(":" not in ref for ref in refs):
                    session = await db.get(ChatSession, session_id, populate_existing=True)
                    if session and session.user_id == user_id and session.delete_at is None:
                        current = await available_secret_references(db, session, {})
                else:
                    current.update(session_secrets.references(session_id).values())
                current.update(f"run-secret:{key}" for key in run_reference_ids)
            if not refs <= current:
                raise ProviderError("Compaction references expired", code="secret.valueRefUnavailable")

        for model in candidates:
            provider = _provider_for_model(ai_settings, model)
            if provider is None:
                continue
            # Only the original destination can reuse the chat's tools, replay state and protected prefix.
            choices = iter(prefixes if model.id == active_model.id else ())
            prefix = next(choices, None)
            skip = None if prefix else "different-model" if model.id != active_model.id else "no-prefix"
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
                use_prefix = prefix is not None
                if not use_prefix:
                    if excerpt is None:
                        excerpt = redactions.sub("[Redacted]", source(target) if callable(source) else source)
                    profile = configured_reasoning_profile(model)
                    options = dict(
                        provider=provider, model=model, tools=[], pseudonymization_enabled=pseudonymization_enabled,
                        timeout=runtime_settings.request_timeout_seconds,
                        reasoning_effort=ReasoningEffort.NONE if profile and ReasoningEffort.NONE in profile.options else None,
                    )
                    options["messages"] = ContextManager.summary_messages(excerpt, reminder=_REMINDER if reminder else None)
                await reset()
                attempts += 1
                started = time.monotonic()
                outcome = "cancelled"
                usage = {}
                try:
                    if prefix:
                        prepared = await asyncio.to_thread(prefix, _REMINDER if reminder else None)
                        if prepared.reused_refs:
                            await check_references()
                        if count_prefix and not prepared.measured_tokens:
                            # Share the turn's probe budget and leave the final chat count available.
                            counted = await count_prefix(prepared, optional=True)
                            if counted is not None:
                                prepared = prepared.priced(counted, "server", measured=counted)
                        options = {"prepared_request": prepared}
                        if prepared.reused_refs:
                            options["check_references"] = check_references
                    result = await ProviderService.complete(
                        db, **options, max_output_tokens=limit,
                        turn_state=ProviderTurnState(turn_state.binding, turn_state.routing_token)
                        if use_prefix and user_id and turn_state and turn_state.routing_token else None,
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
                    if use_prefix and isinstance(exc, ProviderError) and exc.code == "secret.valueRefUnavailable":
                        prefix, skip = None, "references-changed"
                        continue
                    if not isinstance(exc, ProviderError) or exc.code != "agent.contextWindowExceeded":
                        break
                    if use_prefix:
                        prefix = next(choices, None)
                        if prefix is None:
                            skip = "context-overflow"
                        continue
                    if not callable(source) or not excerpt:
                        break
                    # Refit the original history, never truncate the checkpoint or repeat an identical rejection.
                    original_size = original_size or len(excerpt)
                    for share in steps:
                        smaller = redactions.sub("[Redacted]", source(int(original_size * share)))
                        if len(smaller) < len(excerpt):
                            excerpt = smaller
                            break
                    else:
                        break
                else:
                    usage = result.usage
                    content = redactions.sub("[Redacted]", result.content.strip())
                    if result.finish_reason in _OUTPUT_LIMIT_REASONS:
                        # A format reminder or another model would resend the entire history.
                        outcome = "output-limit"
                        raise CompactionError(outcome)
                    if not result.tool_calls and valid_compaction_summary(content):
                        outcome = "completed"
                        if on_update:
                            await on_update(content, False)
                        return SummaryResult(content, model.id, used_prefix=use_prefix, prefix_skip_reason=skip,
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
                            "prefix": use_prefix, "outcome": outcome, "durationMs": duration,
                            **({"prefixSkipReason": skip} if not use_prefix else {}),
                            "receivedCharacters": sum(map(len, parts)),
                            "inputTokens": usage.get("input_tokens"), "cachedInputTokens": usage.get("cached_input_tokens"),
                            "outputTokens": usage.get("output_tokens"), "reasoningTokens": usage.get("reasoning_tokens"),
                        })
    raise CompactionError(failure)

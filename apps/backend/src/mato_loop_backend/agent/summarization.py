from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import mato_loop_backend.agent.run_support as agent_run_support
from mato_loop_backend.agent.projection import (
    INCREMENTAL_SUMMARY,
    SummaryResult,
    compaction_messages,
    valid_compaction_summary,
)
from mato_loop_backend.agent.run_support import _OUTPUT_LIMIT_REASONS, logger
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.providers.output_budget import (
    model_input_capacity,
    output_token_limit,
    raw_input_budget,
)
from mato_loop_backend.providers.reasoning import reasoning_profile
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings
from mato_loop_backend.settings.models import (
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ReasoningEffort,
)


async def summarize(
    cls,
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
    max_requests: int | None = None,
    pseudonymization_enabled: bool | None = None,
) -> SummaryResult:
    helper = next(
        (
            item
            for item in ai_settings.models
            if item.id == ai_settings.compaction_model_id
            and item.enabled
            and item.availability != ModelAvailability.MISSING
            and ModelCapability.CHAT in item.capabilities
        ),
        None,
    )
    candidates = [item for item in (helper, active_model) if item is not None]
    unique_candidates = list({item.id: item for item in candidates}.values())
    attempts = 0
    try:
        # Share one monotonic deadline across provider retries and model fallback.
        # Isolate credential transactions; close outside the deadline before fallback.
        async with (
            AsyncSessionFactory() as db,
            asyncio.timeout(runtime_settings.request_timeout_seconds),
        ):
            queue = list(unique_candidates)
            shrink_steps: dict[UUID, list[float]] = {}
            first_sizes: dict[UUID, int] = {}
            while queue:
                candidate = queue.pop(0)
                if attempts >= (runtime_settings.max_compaction_requests if max_requests is None else max_requests):
                    break
                candidate_provider = agent_run_support._provider_for_model(ai_settings, candidate)
                if candidate_provider is None:
                    continue
                attempts += 1
                model_limit = output_token_limit(candidate)
                effective_output_tokens = min(output_tokens, model_limit or 32_000)
                # Leave room for framing and generation even when a smaller helper is selected.
                source_budget = max(0, raw_input_budget(model_input_capacity(
                    candidate, min(2_048, effective_output_tokens), runtime_settings.safety_reserve_tokens,
                )) - 1_024)
                # The provider's final fit check still handles small inputs and tiny models.
                source_limit = int(min(source_budget, 24_000) * candidate.characters_per_token)
                if steps := shrink_steps.get(candidate.id):
                    # OpenCode retries a rejected request at fixed shares of its first size.
                    source_limit = int(min(source_limit, first_sizes[candidate.id]) * steps[0])
                excerpt = source(source_limit) if callable(source) else source
                first_sizes.setdefault(candidate.id, len(excerpt))
                incremental = excerpt.startswith(INCREMENTAL_SUMMARY)
                messages = compaction_messages(excerpt, incremental=incremental)
                streamed_parts: list[str] = []

                async def on_delta(text: str, parts: list[str] = streamed_parts) -> None:
                    parts.append(text)
                    if on_update is not None:
                        await on_update("".join(parts), False)

                async def on_retry(*_args: Any, parts: list[str] = streamed_parts) -> None:
                    parts.clear()
                    if on_update is not None:
                        await on_update("", False)

                try:
                    if on_update is not None:
                        await on_update("", False)
                    profile = reasoning_profile(
                        candidate.model_id, candidate.discovery_metadata
                    )
                    result = await ProviderService.complete(
                        db,
                        provider=candidate_provider,
                        model=candidate,
                        usage_context=UsageContext(user_id, "compaction", session_id, run_id) if user_id else None,
                        messages=messages,
                        tools=[],
                        pseudonymization_enabled=pseudonymization_enabled,
                        timeout=runtime_settings.request_timeout_seconds,
                        max_output_tokens=effective_output_tokens,
                        reserved_output_tokens=min(256, effective_output_tokens),
                        safety_reserve_tokens=runtime_settings.safety_reserve_tokens,
                        on_delta=on_delta,
                        on_retry=on_retry,
                        reasoning_effort=(
                            ReasoningEffort.NONE
                            if profile is not None
                            and ReasoningEffort.NONE in profile.options
                            else None
                        ),
                    )
                except Exception as exc:
                    logger.warning("Context compaction with model %s failed (%s)", candidate.id, type(exc).__name__)
                    await db.rollback()
                    if (getattr(exc, "code", None) == "agent.contextWindowExceeded"
                            and getattr(exc, "status_code", None) is not None):
                        steps = shrink_steps.get(candidate.id)
                        if steps is None:
                            shrink_steps[candidate.id] = [0.85, 0.7, 0.5, 0.35]
                        elif steps:
                            steps.pop(0)
                        if shrink_steps[candidate.id]:
                            queue.insert(0, candidate)
                    continue
                content = result.content.strip()
                finish_reason = getattr(result, "finish_reason", None)
                valid = not result.tool_calls and finish_reason not in _OUTPUT_LIMIT_REASONS and valid_compaction_summary(
                    content, incremental=incremental)
                budget = (getattr(result, "provider_data", None) or {}).get("output_budget", {})
                logger.log(
                    logging.INFO if valid else logging.WARNING,
                    "Context compaction with model %s (valid=%s, allocated_output_tokens=%s, "
                    "transmitted_max_output_tokens=%s, reasoning_tokens=%s, finish_reason=%s)",
                    candidate.id,
                    valid,
                    budget.get("allocatedOutputTokens"),
                    budget.get("transmittedMaxOutputTokens"),
                    (getattr(result, "usage", None) or {}).get("reasoning_tokens"),
                    finish_reason,
                )
                if valid:
                    if on_update is not None:
                        await on_update(content, False)
                    return SummaryResult(content, candidate.id,
                                         cached_input_tokens=result.usage.get("cached_input_tokens"))
    except TimeoutError:
        logger.warning("Context compaction deadline expired; using deterministic summary")
    source_excerpt = source(6_000) if callable(source) else source
    if len(source_excerpt) > 6_000:
        source_excerpt = (
            "[Older text omitted; use session_read for original messages.]\n" + source_excerpt[-6_000:]
        )
    fallback = (
        "Goal\nContinue the conversation using the retained recent messages.\n\n"
        "Facts and earlier context\n"
        + source_excerpt
    )
    if on_update is not None:
        await on_update(fallback, True)
    return SummaryResult(fallback, None, is_fallback=True)

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.background_compaction import background_compactions
from mato_loop_backend.agent.context import (
    DISCOVERED_TOOLS_CONTEXT,
    ContextHistory,
    ContextManager,
    ContextObservations,
    SkillResultsLoader,
)
from mato_loop_backend.agent.memory_context import MemoryContextSnapshot, MemoryTurn
from mato_loop_backend.agent.noninteractive import noninteractive_policy
from mato_loop_backend.agent.projection import (
    ContextError,
    ContextProjection,
    SummaryResult,
    ToolPreviewCache,
    checkpoint_text,
)
from mato_loop_backend.agent.prompts import memory_context_prompt
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.events import run_events
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.models import AgentRun, ChatSession
from mato_loop_backend.providers.base import ProviderTurnState
from mato_loop_backend.providers.output_budget import output_token_limit
from mato_loop_backend.providers.service import ImageEncodings, PreparationCache, ProviderService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings, InstanceLimits
from mato_loop_backend.settings.models import (
    ModelConfig,
    TrustLevel,
    effective_model_pseudonymization,
)


@dataclass(slots=True)
class TurnCounts:
    """One limit for the entire model request, including changes to the discovery set."""
    remaining: int = 3
    counts: dict[str, int] = field(default_factory=dict)
    preparation_cache: PreparationCache = field(default_factory=PreparationCache, repr=False)

    def next_request(self) -> TurnCounts:
        """Reset server probes and prices; keep only independent preparation work."""
        return TurnCounts(preparation_cache=self.preparation_cache)


async def build_turn_context(
    runtime,
    db: AsyncSession,
    run: AgentRun,
    session: ChatSession,
    *,
    ai_settings: AiSettings,
    model: ModelConfig,
    trust_level: TrustLevel,
    settings: AgentRuntimeSettings,
    instance_limits: InstanceLimits,
    history: ContextHistory,
    system_prompt: str,
    user_profile: dict[str, Any] | None = None,
    runtime_instructions: str,
    offered_tool_names: frozenset[str],
    memory_turn: MemoryTurn,
    memory_read_enabled: bool,
    request_options: dict[str, Any],
    attachment_service: type[AttachmentService],
    session_automations: list[dict[str, Any]] | None = None,
    repository_context_loader: Callable[[], Awaitable[tuple[list[dict], bool]]] | None = None,
    tool_context: str = "",
    discovered_tools: dict[str, str | None] | None = None,
    available_dispatch_names: frozenset[str] | None = None,
    round_context: str = "",
    host_context: dict[str, str] | None = None,
    computer_id: str | None = None,
    replay_binding: dict[str, Any] | None = None,
    pdf_context: dict[str, dict] | None = None,
    session_contexts: dict[UUID, str | dict[str, str]] | None = None,
    load_skill_results: SkillResultsLoader | None = None,
    turn_state: ProviderTurnState | None = None,
    run_reference_ids: Collection[UUID] = (),
    available_secret_references: set[str] | None = None,
    preview_cache: ToolPreviewCache | None = None,
    force_checkpoint: bool = False,
    turn_metadata: dict[UUID, dict] | None = None,
    counts: TurnCounts | None = None,
) -> tuple[ContextProjection, int, int]:
    user_id, session_id, run_id = session.user_id, session.id, run.id
    diagnostics = getattr(run, "_diagnostics_active", False) is True

    def on_compaction(reason: str, estimated: int, threshold: int) -> None:
        schedule_diagnostic_event(session.user_id, "context.compaction.started", component="agent",
                                  session_id=session.id, run_id=run.id, payload={
                                      "reason": reason, "estimatedInputTokens": estimated,
                                      "triggerTokens": threshold,
                                  })

    def on_draft(payload: dict[str, int | str]) -> None:
        schedule_diagnostic_event(user_id, "context.compaction.draft", component="agent",
                                  session_id=session_id, run_id=run_id, payload=payload)

    async def summarize(source, output_tokens, prefixes, background) -> SummaryResult:
        if noninteractive_policy(run) is not None:
            raise ContextError("agent.contextWindowExceeded")
        if not background:
            await run_support._publish_run_phase(run_id, "compacting_context")
        last_summary_publish_at = 0.0
        worker = asyncio.current_task() if background else None

        async def on_update(text: str, is_fallback: bool) -> None:
            nonlocal last_summary_publish_at
            now = time.monotonic()
            if text and not is_fallback and now - last_summary_publish_at < 0.1:
                return
            if text:
                last_summary_publish_at = now
            if background:
                if not is_fallback:
                    background_compactions.update((user_id, session_id), worker, text)
                return
            await run_events.publish(run_id, {
                "type": "context.summary.updated",
                "summary": {"content": text, "isFallback": is_fallback, "status": "streaming"},
            })

        return await runtime._summarize(
            source, output_tokens,
            ai_settings=ai_settings, active_model=model,
            runtime_settings=settings, on_update=on_update,
            user_id=user_id, session_id=session_id, run_id=run_id,
            pseudonymization_enabled=pseudonymization_enabled or None,
            prefixes=prefixes, turn_state=turn_state,
            live_refs=ContextManager.summary_references(available_secret_references, history.active),
            run_reference_ids=run_reference_ids,
            count_prefix=count_request if counting_available and not background else None,
            background=background, diagnostics=diagnostics,
        )

    token_ratio = 1.0
    pseudonymization_enabled = request_options.get("pseudonymization_enabled")
    if pseudonymization_enabled is None:
        pseudonymization_enabled = effective_model_pseudonymization(request_options["provider"], model)

    counts = counts or TurnCounts()
    initial_history = history
    counting_available: bool | None = None
    prepared_request = None
    image_encodings: ImageEncodings = {}
    previous_chat_usage = turn_state.chat_usage if turn_state else None
    preparation = {"requestPreparationMs": 0, "requestPreparationCount": 0, "requestPreparationReuseCount": 0}
    usage_calibration = "not-evaluated"

    async def prepare(messages: list[dict[str, Any]]):
        nonlocal prepared_request
        started = time.monotonic()
        previous = prepared_request
        prepared_request = await ProviderService.prepare_request(
            messages=messages, chat=True, run_id=run_id, cpu_owner=user_id,
            prepared_request=prepared_request, preparation_cache=counts.preparation_cache,
            image_encodings=image_encodings, live_refs=available_secret_references, **request_options,
        )
        preparation["requestPreparationMs"] += round((time.monotonic() - started) * 1000)
        preparation["requestPreparationReuseCount" if prepared_request is previous else "requestPreparationCount"] += 1
        return prepared_request

    if voice := getattr(run, '_voice', None):
        request_options.update(provider=voice.provider, model=voice.model, reasoning_effort=voice.effort,
                               timeout=max(.01, voice.snapshot.deadline - time.monotonic()))
        projection = await ContextManager.voice_turn(
            voice, settings=settings, prepare=prepare, guidance=round_context, repair=(host_context or {}).get('model repair'),
        )
        await ContextManager.seal_chat(db, projection, prepared_request, voice.usage, records=[], run_id=run_id,
                                       safety_reserve_tokens=settings.safety_reserve_tokens, max_output_tokens=1024)
        return projection, 0, 0

    async def count_request(prepared, *, optional=False) -> int | None:
        nonlocal token_ratio
        fingerprint = await prepared.token_fingerprint() if counts.counts else None
        if fingerprint in counts.counts:
            counted = counts.counts[fingerprint]
            token_ratio = counted / max(1, prepared.estimated_input_tokens)
            return counted
        # Reserve the last probe for the final candidate, not another catalog size.
        if counts.remaining <= int(optional):
            return None
        counts.remaining -= 1
        counted = await ProviderService.count_input_tokens(
            db, provider=request_options["provider"], prepared=prepared,
        )
        if counted is not None:
            fingerprint = fingerprint or await prepared.token_fingerprint()
            if fingerprint is not None:
                counts.counts[fingerprint] = counted
                token_ratio = counted / max(1, prepared.estimated_input_tokens)
        return counted

    def usage_estimate(prepared) -> int:
        nonlocal usage_calibration
        estimate = prepared.estimated_input_tokens
        if prepared.api_type not in {"responses", "chat_completions"}:
            usage_calibration = "unsupported-api"
        elif previous_chat_usage is None:
            usage_calibration = "no-sample"
        elif (history := prepared.usage_history) is None:
            usage_calibration = "media-unavailable"
        else:
            calibrated = previous_chat_usage.calibrated_tokens(history, estimate)
            usage_calibration = "history-or-destination-changed" if calibrated is None else "applied"
            return estimate if calibrated is None else calibrated
        return estimate

    async def estimate_request(messages: list[dict[str, Any]]) -> int:
        nonlocal counting_available
        prepared = await prepare(messages)
        if counting_available is None:
            counted = await count_request(prepared)
            counting_available = counted is not None
            if counted is not None:
                return counted
        if counting_available:
            fingerprint = await prepared.token_fingerprint()
            if fingerprint in counts.counts:
                return counts.counts[fingerprint]
            ratio = token_ratio if counts.remaining else max(1.0, token_ratio)
            return math.ceil(prepared.estimated_input_tokens * ratio)
        return usage_estimate(prepared)

    scope_payload = (
        {"total": memory_turn.scope.total, "pinned": memory_turn.scope.pinned}
        if memory_turn.scope is not None else None
    )
    compacted_summary = None
    current_user = history.current_user
    round_observations = {
        "tool guidance": tool_context,
        "round guidance": round_context,
        DISCOVERED_TOOLS_CONTEXT: json.dumps(discovered_tools, sort_keys=True) if discovered_tools else "",
        **(host_context or {}),
    }
    if replay_binding is None:
        replay_binding = ProviderService.context_destination(
            request_options["provider"], trust_level, pseudonymization_enabled,
        )

    background_enabled = (ai_settings._background_compaction_enabled and session.parent_session_id is None
                          and session.session_type == "chat" and not run.automation_origin)

    projection_started = time.monotonic()
    projection_cpu = time.thread_time()
    optional_headroom = 0

    async def estimate_base(messages: list[dict[str, Any]]) -> int:
        return await estimate_request(messages) + optional_headroom

    async def estimate_automation(messages: list[dict[str, Any]], options_left: bool) -> int:
        estimated = await estimate_request(messages)
        counted = await count_request(prepared_request, optional=options_left) if counting_available else None
        return estimated if counted is None else counted

    for attempt in range(2):
        projection = None
        observations = ContextObservations(dict(round_observations), replay_binding, available_dispatch_names, computer_id)

        memory_count = 0
        episode_count = 0
        for candidate_index, (candidate_text, candidate_memory_count, candidate_episode_count) in enumerate(memory_turn.candidates):
            memory_context = memory_turn.current_snapshot.content if memory_turn.current_snapshot else memory_context_prompt(
                memory_text=candidate_text,
                memory_read_enabled=memory_read_enabled,
                memory_read_scope=trust_level,
                memory_scope=scope_payload,
                injected_memory_count=candidate_memory_count,
                injected_episode_count=candidate_episode_count,
                memory_overview_prefetched=memory_turn.overview_prefetched,
                memory_overview_has_more=memory_turn.overview_has_more,
                offered_tool_names=offered_tool_names,
            )
            snapshots = ContextManager.turn_snapshots(turn_metadata, current_user, MemoryContextSnapshot(
                content=memory_context, memory_count=candidate_memory_count, episode_count=candidate_episode_count,
                overview=memory_turn.overview_runtime_state,
            ) if memory_turn.current_snapshot is None and turn_metadata is not None else None)
            try:
                projection = await ContextManager.build(
                    db,
                    chat_session=session,
                    history=history,
                    system_prompt=system_prompt,
                    user_profile=user_profile,
                    runtime_instructions=runtime_instructions,
                    memory_context=memory_context,
                    memory_contexts=memory_turn.historical_contexts,
                    session_contexts=session_contexts,
                    load_skill_results=load_skill_results,
                    replay_destination=replay_binding,
                    model=model,
                    settings=settings,
                    attachment_service=attachment_service(settings=instance_limits, run_id=run.id),
                    pdf_context=pdf_context,
                    current_request=lambda: prepared_request,
                    pseudonymization_enabled=pseudonymization_enabled,
                    summarize=summarize,
                    estimate_request=estimate_base,
                    available_secret_references=available_secret_references,
                    observations=observations,
                    preview_cache=preview_cache,
                    force_checkpoint=force_checkpoint,
                    on_compaction=on_compaction if diagnostics else None,
                    on_draft=on_draft if diagnostics else None,
                    background_enabled=background_enabled,
                )
                memory_count = candidate_memory_count
                episode_count = candidate_episode_count
                break
            except ContextError as exc:
                if exc.code != "agent.contextWindowExceeded" or candidate_index == len(memory_turn.candidates) - 1:
                    raise
        if projection is None:
            raise ContextError("agent.contextWindowExceeded")
        if projection.compacted:
            compacted_summary = projection.context_summary
            history = history.advance(compacted_summary)
            force_checkpoint = False
        base_messages = projection.messages
        await ContextManager.fit_observations(
            projection, history.ordered, observations, estimate_request,
            exact_estimate=estimate_automation,
            repository_loader=repository_context_loader,
            automations=session_automations, snapshots=snapshots,
        )
        if projection.messages != base_messages and projection.estimated_input_tokens > projection.input_budget_tokens:
            if attempt == 0:
                optional_headroom = projection.estimated_input_tokens - await estimate_request(base_messages)
                if optional_headroom > 0:
                    continue
            raise ContextError("agent.contextWindowExceeded")
        prepared = prepared_request
        if counting_available:
            final_count = await count_request(prepared)
            if final_count is None:
                final_count = math.ceil(prepared.estimated_input_tokens * max(1.0, token_ratio))
                prepared = prepared.priced(final_count, "server-calibrated")
            else:
                prepared = prepared.priced(final_count, "server")
            if final_count > projection.input_budget_tokens:
                if attempt:
                    raise ContextError("agent.contextWindowExceeded")
                if projection.messages != base_messages:
                    optional_headroom = max(0, final_count - await estimate_request(base_messages))
                continue
        elif usage_calibration == "applied":
            prepared = prepared.priced(usage_estimate(prepared), "usage-calibrated")
        projection.estimated_input_tokens = prepared.input_tokens
        projection.input_token_source = prepared.count_source
        projection.reserved_output_tokens = prepared.reserved_output_tokens
        projection.preparation.update(preparation, usageCalibration="server-count" if counting_available else usage_calibration)
        break
    projection.preparation["projectionMs"] = round((time.monotonic() - projection_started) * 1000)
    projection.preparation["projectionThreadCpuMs"] = round((time.thread_time() - projection_cpu) * 1000)
    if compacted_summary is not None:
        projection.compacted = True
        projection.context_summary = summary = compacted_summary
        await run_events.publish(run.id, {
            "type": "context.compacted",
            "estimatedInputTokens": projection.estimated_input_tokens,
            "summary": {
                "id": str(summary.id),
                "coveredThroughMessageId": str(summary.covered_through_message_id),
                "content": checkpoint_text(summary.content),
                "isFallback": summary.is_fallback,
                "createdAt": summary.created_at.isoformat() if summary.created_at else None,
            },
        })
        history.require_current_offers(initial_history)
    noninteractive = noninteractive_policy(run)
    usage = (UsageContext(user_id, noninteractive.usage_surface) if noninteractive else
             UsageContext(user_id, "chat", session_id, run_id, session.parent_session_id))
    await ContextManager.seal_chat(db, projection, prepared, usage, records=history.visible,
                                   canonical_records=history.canonical, run_id=run_id,
                                   safety_reserve_tokens=settings.safety_reserve_tokens,
                                   max_output_tokens=output_token_limit(model, noninteractive.max_output_tokens) if noninteractive else None)
    return projection, memory_count, episode_count

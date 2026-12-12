from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.context import (
    DESTINATION_CONTEXT,
    DISCOVERED_TOOLS_CONTEXT,
    ContextManager,
    ContextObservations,
    SkillResultsLoader,
    record_context_updates,
)
from mato_loop_backend.agent.memory_context import MemoryContextSnapshot, MemoryTurn
from mato_loop_backend.agent.projection import (
    INCREMENTAL_SUMMARY,
    ContextError,
    ContextProjection,
    SummaryResult,
    ToolPreviewCache,
    checkpoint_text,
    valid_compaction_summary,
)
from mato_loop_backend.agent.prompts import memory_context_prompt
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.events import run_events
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.models import AgentRun, ChatSession, Message
from mato_loop_backend.providers.base import ProviderError, ProviderImageInput
from mato_loop_backend.providers.output_budget import allocate_output_tokens, output_token_limit
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.token_counting import ChatUsageSample
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings import AgentRuntimeSettings, AiSettings, InstanceLimits
from mato_loop_backend.settings.models import (
    ModelConfig,
    TrustLevel,
    effective_model_pseudonymization,
)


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
    records: list[Message],
    system_prompt: str,
    user_profile: dict[str, Any] | None = None,
    runtime_instructions: str,
    schemas: list[dict[str, Any]],
    offered_tool_names: frozenset[str],
    memory_turn: MemoryTurn,
    memory_read_enabled: bool,
    request_options: dict[str, Any],
    live_tool_calls: dict[UUID, list[dict[str, Any]]],
    ephemeral_images: dict[tuple[UUID, int, str, int], ProviderImageInput],
    attachment_service: type[AttachmentService],
    tool_snapshots: list[dict[str, Any]] | None = None,
    session_automations: list[dict[str, Any]] | None = None,
    repository_context_loader: Callable[..., Awaitable[str]] | None = None,
    repository_entries: dict[str, dict] | None = None,
    repository_workspace: tuple[str, str] | None = None,
    tool_context: str = "",
    discovered_tools: dict[str, str] | None = None,
    available_dispatch_names: frozenset[str] | None = None,
    round_context: str = "",
    host_context: dict[str, str] | None = None,
    computer_scope: tuple[str | None, frozenset[str]] | None = None,
    replay_binding: dict[str, Any] | None = None,
    pdf_context: dict[str, dict] | None = None,
    session_contexts: dict[UUID, str | dict[str, str]] | None = None,
    load_skill_results: SkillResultsLoader | None = None,
    previous_chat_usage: ChatUsageSample | None = None,
    available_secret_references: set[str] | None = None,
    preview_cache: ToolPreviewCache | None = None,
    force_checkpoint: bool = False,
) -> tuple[ContextProjection, int, int]:
    prefix_attempts = 0

    def on_compaction(reason: str, estimated: int, threshold: int) -> None:
        schedule_diagnostic_event(session.user_id, "context.compaction.started", component="agent",
                                  session_id=session.id, run_id=run.id, payload={
                                      "reason": reason, "estimatedInputTokens": estimated,
                                      "triggerTokens": threshold,
                                  })

    async def summarize(source: str | Callable[[int], str], output_tokens: int) -> SummaryResult:
        await run_support._publish_run_phase(run.id, "compacting_context")
        last_summary_publish_at = 0.0

        async def on_update(text: str, is_fallback: bool) -> None:
            nonlocal last_summary_publish_at
            now = time.monotonic()
            if text and not is_fallback and now - last_summary_publish_at < 0.1:
                return
            if text:
                last_summary_publish_at = now
            await run_events.publish(run.id, {
                "type": "context.summary.updated",
                "summary": {"content": text, "isFallback": is_fallback, "status": "streaming"},
            })

        return await runtime._summarize(
            source, output_tokens,
            ai_settings=ai_settings, active_model=model,
            runtime_settings=settings, on_update=on_update,
            user_id=session.user_id, session_id=session.id, run_id=run.id,
            **({"pseudonymization_enabled": True} if pseudonymization_enabled else {}),
            **({"max_requests": max(0, settings.max_compaction_requests - prefix_attempts)} if prefix_attempts else {}),
        )

    token_ratio = 1.0
    pseudonymization_enabled = request_options.get("pseudonymization_enabled")
    if pseudonymization_enabled is None:
        pseudonymization_enabled = effective_model_pseudonymization(request_options["provider"], model)

    async def prefix_summary(source, limit, prefix):
        nonlocal prefix_attempts
        if ai_settings.compaction_model_id not in (None, model.id):
            reason = "helper-model"
        elif prefix_attempts >= settings.max_compaction_requests:
            reason = "request-budget"
        elif any(message.get("attachments") for message in prefix):
            reason = "attachments"
        else:
            reason = None
        if reason is not None:
            run_support.logger.info("Prefix compaction skipped: %s", reason)
            return None
        # Changing tool_choice can remove the tool schema from the provider's rendered prefix.
        # This path only consumes text; it rejects tool-call results without dispatching them.
        incremental = source.startswith(INCREMENTAL_SUMMARY)
        messages = ContextManager.summary_request(prefix, incremental=incremental)
        await run_support._publish_run_phase(run.id, "compacting_context")
        try:
            chat = await ProviderService.prepare_request(messages=messages, **request_options)
            estimated = (math.ceil(chat.estimated_input_tokens * token_ratio) if counting_available
                          else chat.estimated_input_tokens)
            reserve = min(output_token_limit(model, limit) or limit, 256)
            allocate_output_tokens(model, estimated, requested=limit, reserved_output_tokens=reserve,
                                   safety_reserve_tokens=settings.safety_reserve_tokens)
            prefix_attempts += 1
            async with asyncio.timeout(settings.request_timeout_seconds), AsyncSessionFactory() as summary_db:
                result = await ProviderService.complete(
                    summary_db, **request_options, messages=messages, max_output_tokens=limit,
                    estimated_input_tokens=estimated, reserved_output_tokens=reserve,
                    safety_reserve_tokens=settings.safety_reserve_tokens,
                    usage_context=UsageContext(session.user_id, "compaction", session.id, run.id),
                )
        except Exception as exc:
            run_support.logger.info("Prefix compaction unavailable: %s", exc.code if isinstance(exc, ProviderError) else type(exc).__name__)
            return None
        accepted = (not result.tool_calls and result.finish_reason not in run_support._OUTPUT_LIMIT_REASONS
                    and valid_compaction_summary(result.content, incremental=incremental))
        cached = result.usage.get("cached_input_tokens")
        run_support.logger.info("Prefix compaction: comparison=%s input=%s cacheRead=%s accepted=%s",
                                result.cache_diagnostic, result.usage.get("input_tokens"), cached, accepted)
        if accepted:
            return SummaryResult(result.content.strip(), model.id, cached_input_tokens=cached, used_prefix=True)
        return None
    server_counts: dict[str, int] = {}
    counting_available: bool | None = None
    prepared_request = None
    preparation = {"requestPreparationMs": 0, "requestPreparationCount": 0, "requestPreparationReuseCount": 0}
    usage_calibration = "not-evaluated"

    async def prepare(messages: list[dict[str, Any]]):
        nonlocal prepared_request
        started = time.monotonic()
        previous = prepared_request
        messages, images = ContextManager.provider_inputs(
            messages, ephemeral_images, model=model, target_trust_level=trust_level,
        )
        prepared_request = await ProviderService.prepare_request(
            messages=messages, image_inputs=images, prepared_request=prepared_request, **request_options
        )
        preparation["requestPreparationMs"] += round((time.monotonic() - started) * 1000)
        preparation["requestPreparationReuseCount" if prepared_request is previous else "requestPreparationCount"] += 1
        return prepared_request

    async def count_request(prepared) -> int | None:
        nonlocal token_ratio
        fingerprint = prepared.input_token_fingerprint if counting_available else None
        if fingerprint in server_counts:
            return server_counts[fingerprint]
        counted = await ProviderService.count_input_tokens(
            db, provider=request_options["provider"], prepared=prepared,
        )
        if counted is not None:
            fingerprint = fingerprint or prepared.input_token_fingerprint
            if fingerprint is not None:
                server_counts[fingerprint] = counted
                token_ratio = counted / max(1, prepared.estimated_input_tokens)
        return counted

    def usage_estimate(prepared) -> int:
        nonlocal usage_calibration
        estimate = prepared.estimated_input_tokens
        if prepared.api_type not in {"responses", "chat_completions"}:
            usage_calibration = "unsupported-api"
        elif previous_chat_usage is None:
            usage_calibration = "no-sample"
        elif prepared.has_media:
            usage_calibration = "media"
        else:
            calibrated = previous_chat_usage.calibrated_tokens(prepared.usage_history, estimate)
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
            fingerprint = prepared.input_token_fingerprint
            if fingerprint in server_counts:
                return server_counts[fingerprint]
            return math.ceil(prepared.estimated_input_tokens * token_ratio)
        return usage_estimate(prepared)

    scope_payload = (
        {"total": memory_turn.scope.total, "pinned": memory_turn.scope.pinned}
        if memory_turn.scope is not None else None
    )
    compacted_summary = None
    selected_memory_snapshot = None
    tool_binding = {"trust": trust_level.value}
    round_observations = {
        "tool guidance": (tool_context, tool_binding),
        "round guidance": (round_context, {}),
        DISCOVERED_TOOLS_CONTEXT: (json.dumps(discovered_tools, sort_keys=True) if discovered_tools else "", tool_binding),
    }
    host_context = host_context or {}
    if replay_binding is None:
        replay_binding = ProviderService.context_destination(
            request_options["provider"], trust_level, pseudonymization_enabled,
        )
    round_observations.update((key, (host_context.get(key, ""), replay_binding)) for key in sorted(DESTINATION_CONTEXT))
    round_observations.update((key, (text, replay_binding)) for key, text in host_context.items())
    projection_started = time.monotonic()
    optional_headroom = 0

    async def estimate_base(messages: list[dict[str, Any]]) -> int:
        return await estimate_request(messages) + optional_headroom

    async def estimate_automation(messages: list[dict[str, Any]]) -> int:
        estimated = await estimate_request(messages)
        counted = await count_request(prepared_request) if counting_available else None
        return estimated if counted is None else counted

    async def load_repository(*, fits_context) -> str:
        assert repository_context_loader is not None
        started = time.monotonic()
        try:
            return await repository_context_loader(fits_context=fits_context)
        finally:
            elapsed = round((time.monotonic() - started) * 1000)
            preparation["repositoryInstructionsMs"] = preparation.get("repositoryInstructionsMs", 0) + elapsed

    for attempt in range(2):
        projection = None
        observations = ContextObservations(dict(round_observations), replay_binding, trust_level,
                                           repository_workspace, repository_entries if repository_entries is not None else {},
                                           available_dispatch_names, computer_scope)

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
            try:
                projection = await ContextManager.build(
                    db,
                    chat_session=session,
                    records=records,
                    system_prompt=system_prompt,
                    user_profile=user_profile,
                    runtime_instructions=runtime_instructions,
                    memory_context=memory_context,
                    memory_contexts=memory_turn.historical_contexts,
                    session_contexts=session_contexts,
                    load_skill_results=load_skill_results,
                    replay_destination=replay_binding,
                    tool_snapshots=tool_snapshots,
                    tool_schemas=schemas,
                    model=model,
                    target_trust_level=trust_level,
                    settings=settings,
                    attachment_service=attachment_service(settings=instance_limits, run_id=run.id),
                    pdf_context=pdf_context,
                    pseudonymization_enabled=pseudonymization_enabled,
                    summarize=summarize,
                    summarize_fitted=summarize,
                    summarize_prefix=prefix_summary,
                    estimate_request=estimate_base,
                    live_tool_calls=live_tool_calls,
                    available_secret_references=available_secret_references,
                    observations=observations,
                    preview_cache=preview_cache,
                    force_checkpoint=force_checkpoint,
                    on_compaction=on_compaction if getattr(run, "_diagnostics_active", False) is True else None,
                )
                memory_count = candidate_memory_count
                episode_count = candidate_episode_count
                if memory_turn.current_snapshot is None:
                    # Preserve the absence of an envelope across later tool rounds, too.
                    selected_memory_snapshot = MemoryContextSnapshot(
                        content=memory_context, memory_count=memory_count, episode_count=episode_count,
                        overview=memory_turn.overview_runtime_state,
                    ).model_dump(mode="json")
                break
            except ContextError as exc:
                if exc.code != "agent.contextWindowExceeded" or candidate_index == len(memory_turn.candidates) - 1:
                    raise
        if projection is None:
            raise ContextError("agent.contextWindowExceeded")
        if projection.compacted:
            compacted_summary = projection.context_summary
            force_checkpoint = False
        base_messages = projection.messages
        base_tokens, context_updates = await ContextManager.fit_observations(
            projection, records, observations, estimate_request,
            exact_estimate=estimate_automation,
            repository_loader=load_repository if repository_context_loader is not None else None,
            automations=session_automations,
        )
        if projection.messages != base_messages and projection.estimated_input_tokens > projection.input_budget_tokens:
            if attempt == 0:
                optional_headroom = projection.estimated_input_tokens - base_tokens
                if optional_headroom > 0:
                    continue
            raise ContextError("agent.contextWindowExceeded")
        if optional_headroom and projection.messages == base_messages:
            projection.estimated_input_tokens = await estimate_request(base_messages)
        prepared = await prepare(projection.messages)
        if counting_available:
            final_count = await count_request(prepared)
            projection.input_token_source = "server-calibrated"
            if final_count is not None:
                if final_count > projection.input_budget_tokens:
                    if attempt == 0:
                        if projection.messages != base_messages:
                            optional_headroom = max(0, final_count - await estimate_request(base_messages))
                        # Refit with the exact base count even when there is no optional context.
                        continue
                    raise ContextError("agent.contextWindowExceeded")
                projection.estimated_input_tokens = final_count
                projection.input_token_source = "server"
                projection.counted_input_fingerprint = prepared.input_token_fingerprint
        else:
            calibrated = usage_estimate(prepared)
            if calibrated != prepared.estimated_input_tokens:
                projection.estimated_input_tokens = calibrated
                projection.input_token_source = "usage-calibrated"
                projection.counted_input_fingerprint = prepared.input_token_fingerprint
        projection.prepared_request = prepared
        projection.preparation = {
            **preparation, "usageCalibration": "server-count" if counting_available else usage_calibration,
        }
        break
    projection.preparation["projectionMs"] = round((time.monotonic() - projection_started) * 1000)
    record_context_updates(records, context_updates)
    current_user = next((item for item in reversed(records) if item.role == "user" and item.error_code is None), None)
    if current_user is not None and selected_memory_snapshot is not None:
        data = current_user.provider_data or {}
        metadata = data.get("_matoloop", {})
        current_user.provider_data = {**data, "_matoloop": {**metadata, "memoryContext": selected_memory_snapshot}}
    if context_updates or (current_user is not None and selected_memory_snapshot is not None):
        await db.commit()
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
    return projection, memory_count, episode_count

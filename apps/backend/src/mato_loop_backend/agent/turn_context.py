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
    DISCOVERED_TOOLS_CONTEXT,
    PROJECTED_CONTEXT_UPDATE,
    ContextManager,
    SkillResultsLoader,
    project_context_updates,
    record_context_updates,
)
from mato_loop_backend.agent.memory_context import MemoryTurn, memory_context_snapshot
from mato_loop_backend.agent.projection import (
    INCREMENTAL_SUMMARY,
    ContextError,
    ContextProjection,
    SummaryResult,
    checkpoint_text,
    compaction_messages,
    model_browser_observations,
    valid_compaction_summary,
)
from mato_loop_backend.agent.prompts import automation_context_prompt, memory_context_prompt
from mato_loop_backend.agent.repository_instructions import repository_instruction_update
from mato_loop_backend.db.session import AsyncSessionFactory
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


def saved_runtime_history(records: list[Message]) -> dict[UUID, str]:
    return {item.id: saved["text"] for item in records if item.role == "user"
            and isinstance(saved := (item.provider_data or {}).get("_matoloop", {}).get("runtimeContext"), dict)
            and saved.get("replaySafe") is True and isinstance(saved.get("text"), str)}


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
    round_context: str = "",
    pdf_context: dict[str, dict] | None = None,
    runtime_context: str | None = None,
    revocable_context: str = "",
    runtime_history: dict[UUID, str] | None = None,
    session_contexts: dict[UUID, str | dict[str, str]] | None = None,
    load_skill_results: SkillResultsLoader | None = None,
    previous_chat_usage: ChatUsageSample | None = None,
    available_secret_references: set[str] | None = None,
) -> tuple[ContextProjection, int, int]:
    prefix_attempts = 0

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
        elif not prefix or prefix_attempts >= settings.max_compaction_requests:
            reason = "unavailable"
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
        prompt = compaction_messages("", incremental=incremental)[-1]
        prompt = {**prompt, "content": prompt["content"].replace("conversation below", "conversation above").rstrip()
                  + "\nDo not call tools. Return only the summary."}
        messages = [*model_browser_observations(prefix), prompt]
        await run_support._publish_run_phase(run.id, "compacting_context")
        try:
            chat = await ProviderService.prepare_request(messages=messages, **request_options)
            estimated = (math.ceil(chat.estimated_input_tokens * token_ratio) if counting_available
                         else usage_estimate(chat))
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

    async def prepare(messages: list[dict[str, Any]]):
        nonlocal prepared_request
        started = time.monotonic()
        previous = prepared_request
        messages, images = run_support._project_ephemeral_images(
            model_browser_observations(messages), ephemeral_images,
            model=model, target_trust_level=trust_level,
        )
        prepared_request = await ProviderService.prepare_request(
            messages=messages, image_inputs=images, prepared_request=prepared_request, **request_options
        )
        preparation["requestPreparationMs"] += round((time.monotonic() - started) * 1000)
        preparation["requestPreparationReuseCount" if prepared_request is previous else "requestPreparationCount"] += 1
        return prepared_request

    async def count_request(prepared) -> int | None:
        nonlocal token_ratio
        fingerprint = prepared.input_token_fingerprint
        if fingerprint in server_counts:
            return server_counts[fingerprint]
        counted = await ProviderService.count_input_tokens(
            db, provider=request_options["provider"], prepared=prepared,
        )
        if counted is not None and fingerprint is not None:
            server_counts[fingerprint] = counted
            token_ratio = counted / max(1, prepared.estimated_input_tokens)
        return counted

    def usage_estimate(prepared) -> int:
        estimate = prepared.estimated_input_tokens
        if previous_chat_usage is not None and prepared.api_type in {"responses", "chat_completions"}:
            return previous_chat_usage.calibrated_tokens(prepared.request, estimate, responses=prepared.api_type == "responses")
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

    def place_round_guidance(messages):
        projected, _ = project_context_updates(
            messages, records, round_observations,
            lambda update: update["key"] == "round guidance" or update["binding"] == tool_binding,
        )
        return projected

    def authorized(update: dict, repository_paths: set[str]) -> bool:
        if update["key"] in {"tool guidance", DISCOVERED_TOOLS_CONTEXT}:
            return update["binding"] == tool_binding
        if update["key"] != "repository":
            return True
        binding = update["binding"]
        if binding.get("trust") != trust_level.value:
            return False
        previous_workspace = binding.get("workspace", [])
        workspace = list(repository_workspace or ())
        paths = binding.get("paths", ())
        if previous_workspace == workspace:
            return repository_paths.issuperset(paths)
        # A directory change on the same computer ends the old rules' scope, not their history.
        # New rules still come only from the current authorized discovery.
        return (len(previous_workspace) == len(workspace) == 2
                and previous_workspace[0] == workspace[0]
                and all(path not in (repository_entries or {}) or path in repository_paths for path in paths))

    projection_started = time.monotonic()
    optional_headroom = 0

    async def estimate_base(messages: list[dict[str, Any]]) -> int:
        return await estimate_request(messages) + optional_headroom

    for attempt in range(2):
        projection = None

        memory_count = 0
        episode_count = 0
        for candidate_index, (candidate_text, candidate_memory_count, candidate_episode_count) in enumerate(memory_turn.candidates):
            memory_context = memory_turn.current_snapshot["content"] if memory_turn.current_snapshot else memory_context_prompt(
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
                    runtime_instructions=runtime_instructions,
                    runtime_context=runtime_context,
                    revocable_context=revocable_context,
                    memory_context=memory_context,
                    memory_contexts=memory_turn.historical_contexts,
                    session_contexts=session_contexts,
                    load_skill_results=load_skill_results,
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
                    runtime_history=runtime_history,
                    project_updates=place_round_guidance,
                )
                memory_count = candidate_memory_count
                episode_count = candidate_episode_count
                selected_memory_snapshot = memory_turn.current_snapshot or memory_context_snapshot(
                    memory_context, candidate_text, session, trust_level,
                )
                if selected_memory_snapshot is not None:
                    selected_memory_snapshot = {**selected_memory_snapshot, "memory_count": memory_count,
                                                "episode_count": episode_count}
                break
            except ContextError as exc:
                if exc.code != "agent.contextWindowExceeded" or candidate_index == len(memory_turn.candidates) - 1:
                    raise
        if projection is None:
            raise ContextError("agent.contextWindowExceeded")
        if projection.compacted:
            compacted_summary = projection.context_summary
        candidate_tokens = projection.estimated_input_tokens
        observations = dict(round_observations)
        if session_automations is not None:
            observations["automation"] = ("", {})
        base_messages = projection.messages
        # Rebuild all persisted updates in one chronological pass. The initial fit
        # includes round guidance so its size is already reserved.
        base_without_updates = [message for message in base_messages if not message.get(PROJECTED_CONTEXT_UPDATE)]
        repository_paths: set[str] = set()

        def project_updates(base=base_without_updates, live=observations, paths=repository_paths):
            return project_context_updates(
                base, records, live, lambda update: authorized(update, paths),
                delta_renderers={"repository": repository_instruction_update},
            )

        async def fits_context(context: str, included: frozenset[str] = frozenset(), projection: ContextProjection = projection,
                               paths=repository_paths, live=observations, project=project_updates) -> bool:
            nonlocal candidate_tokens
            # Discovery rechecks the current read policy, including for previously loaded files.
            paths.clear()
            paths.update(path for path, entry in (repository_entries or {}).items()
                         if entry["status"] in {"loaded", "available", "inactive"} or entry.get("authorizedMissing"))
            live["repository"] = (context, {
                "workspace": list(repository_workspace or ()), "trust": trust_level.value,
                "paths": sorted(included),
            })
            messages, _ = project()
            candidate_tokens = await estimate_request(messages)
            return candidate_tokens <= projection.input_budget_tokens

        if repository_context_loader is not None:
            repository_started = time.monotonic()
            repository_context = await repository_context_loader(fits_context=fits_context)
            preparation["repositoryInstructionsMs"] = preparation.get("repositoryInstructionsMs", 0) + round((time.monotonic() - repository_started) * 1000)
            if observations.get("repository", (None,))[0] != repository_context:
                await fits_context(repository_context)
        if session_automations:
            entries = [{
                **{key: item[key] for key in ("id", "name", "revision", "enabled", "triggers", "nextRunAt") if key in item},
                "taskExcerpt": item.get("task", "")[:240], "scheduleCount": len(item.get("schedules", [])),
            } for item in session_automations]
            while True:
                context = automation_context_prompt(entries, omitted_count=len(session_automations) - len(entries))
                observations["automation"] = (context, {})
                messages, _ = project_updates()
                candidate_tokens = await estimate_request(messages)
                if counting_available:
                    counted = await count_request(prepared_request)
                    if counted is not None:
                        candidate_tokens = counted
                if candidate_tokens <= projection.input_budget_tokens:
                    break
                if not entries:
                    observations["automation"] = ("", {})
                    break
                entries = entries[:len(entries) // 2]
        projection.messages, context_updates = project_updates()
        if projection.messages != base_messages:
            projection.estimated_input_tokens = await estimate_request(projection.messages)
            if projection.estimated_input_tokens > projection.input_budget_tokens:
                if attempt == 0:
                    optional_headroom = projection.estimated_input_tokens - await estimate_request(base_messages)
                    if optional_headroom > 0:
                        continue
                raise ContextError("agent.contextWindowExceeded")
        elif optional_headroom:
            projection.estimated_input_tokens = await estimate_request(base_messages)
        prepared = await prepare(projection.messages)
        if counting_available:
            final_count = await count_request(prepared)
            projection.input_token_source = "server-calibrated"
            if final_count is not None:
                if final_count > projection.input_budget_tokens:
                    if attempt == 0:
                        optional_headroom = final_count - await estimate_request(base_messages)
                        if optional_headroom > 0:
                            continue
                    raise ContextError("agent.contextWindowExceeded")
                projection.estimated_input_tokens = final_count
                projection.input_token_source = "server"
                projection.counted_input_fingerprint = prepared.input_token_fingerprint
        elif usage_estimate(prepared) > prepared.estimated_input_tokens:
            projection.input_token_source = "usage-calibrated"
        projection.prepared_request = prepared
        projection.preparation = preparation
        break
    preparation["projectionMs"] = round((time.monotonic() - projection_started) * 1000)
    record_context_updates(records, context_updates)
    current_user = next((item for item in reversed(records) if item.role == "user"), None)
    if current_user is not None:
        data = current_user.provider_data or {}
        metadata = data.get("_matoloop", {})
        updated = dict(metadata)
        if selected_memory_snapshot is not None:
            updated["memoryContext"] = selected_memory_snapshot
        if updated != metadata:
            current_user.provider_data = {**data, "_matoloop": updated}
    if context_updates or selected_memory_snapshot is not None:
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

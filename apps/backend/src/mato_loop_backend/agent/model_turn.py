from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.activity import reasoning_activity_label
from mato_loop_backend.agent.noninteractive import noninteractive_policy
from mato_loop_backend.agent.projection import ContextProjection
from mato_loop_backend.agent.research import _research_snapshot
from mato_loop_backend.agent.run_contracts import _VisibleResponse
from mato_loop_backend.agent.run_support import GATED_DELTA_CHARACTERS, logger
from mato_loop_backend.agent.subagents import has_children
from mato_loop_backend.diagnostics.service import (
    diagnostic_access_active,
    schedule_diagnostic_event,
)
from mato_loop_backend.events import run_events
from mato_loop_backend.memory.episode_indexing import EpisodeIndexService
from mato_loop_backend.models import AgentRun, ChatSession, Message, WebSearchPolicy
from mato_loop_backend.providers.base import (
    ProviderError,
    ProviderResult,
    ProviderTurnState,
    PublicReasoning,
    ToolCall,
)
from mato_loop_backend.providers.output_budget import output_token_limit
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.sessions.serialization import tool_calls_payload
from mato_loop_backend.settings import AgentRuntimeSettings
from mato_loop_backend.settings.models import ModelConfig, TrustLevel


@dataclass
class ModelTurn:
    result: ProviderResult
    started_at: float
    duration_ms: int
    timing: dict[str, int | None]
    streamed_reasoning: dict[str, Any]
    diagnostics_active: bool


class ProviderContextRejected(ProviderError):
    """The provider rejected the input before any model output was observed."""


async def complete_model_turn(
    runtime,
    db: AsyncSession,
    run: AgentRun,
    session: ChatSession,
    visible_response: _VisibleResponse,
    *,
    projection: ContextProjection,
    model: ModelConfig,
    trust_level: TrustLevel,
    request_options: dict[str, Any],
    settings: AgentRuntimeSettings,
    schemas: list[dict[str, Any]],
    model_request: int,
    user_message: Message | None,
    hold_response: bool,
    model_selection: dict[str, str | bool] | None = None,
    provider_turn_state: ProviderTurnState | None = None,
    before_transport: Callable[[], Awaitable[None]] | None = None,
) -> ModelTurn | None:
    visible_response.reset()
    visible_response.user_message_created_at = user_message.created_at if user_message else None
    user_message_id = str(user_message.id) if user_message else None
    started_at = time.monotonic()
    timing: dict[str, int | None] = {"firstReasoningMs": None, "firstTextMs": None, "firstToolCallMs": None}
    held_text: list[str] = []

    def mark_first_signal(key: str) -> None:
        if timing[key] is None:
            timing[key] = max(0, round((time.monotonic() - started_at) * 1_000))

    async def on_delta(text: str) -> None:
        mark_first_signal("firstTextMs")
        if hold_response:
            held_text.append(text)
            return
        visible_response.content_parts.append(text)
        await run_events.publish(run.id, {"type": "message.delta", "delta": text})

    empty_reasoning: dict[str, Any] = {
        "text": "", "kind": "content", "summaryText": "",
        "summaryLabel": None, "lastPublished": 0.0,
    }
    streamed_reasoning = empty_reasoning.copy()

    async def on_reasoning(text: str, kind: str) -> None:
        if not text:
            return
        mark_first_signal("firstReasoningMs")
        streamed_reasoning["kind"] = kind
        streamed_reasoning["text"] += text
        summary_became_available = False
        if kind == "summary":
            streamed_reasoning["summaryText"] += text
            summary_label = reasoning_activity_label(
                {"kind": "summary", "text": streamed_reasoning["summaryText"]}
            )
            if summary_label != "Nachdenken":
                summary_became_available = streamed_reasoning["summaryLabel"] is None
                streamed_reasoning["summaryLabel"] = summary_label
        if hold_response:
            return
        now = time.monotonic()
        if now - streamed_reasoning["lastPublished"] < 0.1 and not summary_became_available:
            return
        streamed_reasoning["lastPublished"] = now
        payload = {
            "kind": streamed_reasoning["kind"], "text": streamed_reasoning["text"],
            "status": "streaming", "reasoningTokens": None,
            "observedDurationMs": None,
        }
        await run_events.publish(run.id, {
            "type": "reasoning.updated", "reasoning": payload,
            "activityLabel": streamed_reasoning["summaryLabel"] or reasoning_activity_label(payload),
        })
        visible_response.reasoning = payload

    async def on_warning(code: str) -> None:
        if code in visible_response.warnings:
            return
        visible_response.warnings.append(code)
        await run_events.publish(run.id, {
            "type": "run.warning", "code": code, "modelRequest": model_request,
        })

    await run_support._publish_run_phase(
        run.id, "waiting_model", modelRequest=model_request, userMessageId=user_message_id,
        modelSelection=model_selection,
    )
    diagnostics_active = (
        session.session_type != "ephemeral"
        and await diagnostic_access_active(db, session.user_id)
    )
    noninteractive = noninteractive_policy(run)
    run._diagnostics_active = diagnostics_active

    async def on_provider_retry(
        attempt: int, total: int, status_code: int | None, error_code: str, delay: float,
    ) -> None:
        held_text.clear()
        streamed_reasoning.update(empty_reasoning)
        if visible_response.content_parts or visible_response.reasoning:
            visible_response.content_parts.clear()
            visible_response.reasoning = None
            await run_events.publish(run.id, {"type": "message.continued"})
        logger.info(
            "Agent run %s retrying provider request (attempt %s/%s, status %s, code %s)",
            run.id, attempt, total, status_code, error_code,
        )
        await run_support._publish_run_phase(
            run.id, "waiting_model", modelRequest=model_request,
            providerAttempt=attempt, providerAttemptTotal=total, providerRetryDelay=delay,
            userMessageId=user_message_id, modelSelection=model_selection,
        )
        if diagnostics_active:
            schedule_diagnostic_event(
                session.user_id, "model.retry", component="provider",
                session_id=session.id, run_id=run.id,
                correlation_id=f"model:{model_request}",
                payload={
                    "attempt": attempt, "totalAttempts": total,
                    "statusCode": status_code, "errorCode": error_code, "delaySeconds": delay,
                },
            )

    prepared = projection.prepared_request
    if prepared is None:
        raise RuntimeError("Chat context must be prepared before dispatch")
    request_messages = await asyncio.to_thread(lambda: prepared.source_messages)
    correlation_id = f"model:{model_request}"
    tool_names = {
        call["id"]: call["name"]
        for message in request_messages for call in message.get("tool_calls") or ()
    } if diagnostics_active else {}
    cache_tool_results = {
        message["tool_call_id"]: {
            "messageId": message["source_message_id"],
            "toolName": tool_names.get(message["tool_call_id"]),
            **projection.tool_result_diagnostics.get(message["source_message_id"], {}),
        }
        for message in request_messages
        if message.get("role") == "tool"
        and message.get("tool_call_id") and message.get("source_message_id")
    } if diagnostics_active else {}

    def on_transport_event(event_type: str, payload: dict) -> None:
        schedule_diagnostic_event(session.user_id, event_type, component="provider", session_id=session.id,
                                  run_id=run.id, correlation_id=correlation_id, payload=payload)
    if diagnostics_active:
        provider = request_options["provider"]
        schedule_diagnostic_event(
            session.user_id, "model.started", component="provider",
            session_id=session.id, run_id=run.id, correlation_id=correlation_id,
            payload={
                "providerId": str(provider.id), "providerName": provider.name,
                "adapterType": provider.adapter_type,
                "modelConfigId": str(model.id), "modelId": model.model_id,
                "trustLevel": trust_level.value,
                "reasoningEffort": request_options["reasoning_effort"],
                "toolChoice": request_options["tool_choice"],
                "timeoutSeconds": request_options["timeout"],
                "estimatedInputTokens": projection.estimated_input_tokens,
                "reservedOutputTokens": projection.reserved_output_tokens,
                "imageCount": prepared.image_count,
                "messages": [{key: value for key, value in message.items() if key != "provider_data"}
                             for message in request_messages], "tools": schemas,
            },
        )
    if await runtime._await_continuations(run.id):
        await runtime._resume_continuation(db, run, visible_response)
        return None
    output_cap = output_token_limit(model, noninteractive.max_output_tokens) if noninteractive else None
    reserved_output_tokens = projection.reserved_output_tokens
    if output_cap is not None and reserved_output_tokens is not None:
        # The chat reserve can exceed a run's output cap; reserving more than may be sent always fails.
        reserved_output_tokens = min(reserved_output_tokens, output_cap)
    runtime._provider_active_runs.add(run.id)
    try:
        result = await ProviderService.complete(
            db, **request_options,
            messages=request_messages,
            estimated_input_tokens=projection.estimated_input_tokens,
            counted_input_fingerprint=projection.counted_input_fingerprint,
            reserved_output_tokens=reserved_output_tokens,
            safety_reserve_tokens=settings.safety_reserve_tokens,
            prepared_request=prepared,
            on_delta=on_delta, on_reasoning=on_reasoning,
            on_warning=on_warning, on_retry=on_provider_retry,
            can_retry_stream=lambda: not visible_response.content.strip(),
            on_transport_event=on_transport_event if diagnostics_active else None,
            on_tool_signal=lambda: mark_first_signal("firstToolCallMs"),
            turn_state=provider_turn_state,
            # End context and credential preparation before waiting on the provider.
            # The run keeps its execution slot, not its database connection.
            before_transport=before_transport or db.commit,
            usage_context=(UsageContext(session.user_id, noninteractive.usage_surface) if noninteractive else
                           UsageContext(session.user_id, "chat", session.id, run.id, session.parent_session_id)),
            **({"max_output_tokens": output_cap} if noninteractive else {}),
            cache_model_request=model_request,
            cache_checkpoint=projection.context_summary.id if projection.context_summary is not None else None,
            cache_tool_results=cache_tool_results,
        )
    except asyncio.CancelledError:
        if run.id in runtime._user_cancelled_runs or run.id not in runtime._pending_continuations:
            raise
        asyncio.current_task().uncancel()
        await runtime._await_continuations(run.id)
        await runtime._resume_continuation(db, run, visible_response)
        return None
    except Exception as exc:
        if diagnostics_active:
            payload: dict[str, Any] = {"exceptionClass": type(exc).__name__}
            if isinstance(exc, ProviderError):
                payload["errorCode"] = exc.public_code
                if exc.status_code is not None:
                    payload["statusCode"] = exc.status_code
                payload.update(exc.provider_error_diagnostic)
            schedule_diagnostic_event(
                session.user_id, "model.failed", component="provider",
                session_id=session.id, run_id=run.id, correlation_id=correlation_id,
                payload=payload,
            )
        if (isinstance(exc, ProviderError) and exc.code == "agent.contextWindowExceeded"
                and exc.status_code is not None and all(signal is None for signal in timing.values())):
            raise ProviderContextRejected(str(exc), code=exc.code, status_code=exc.status_code) from exc
        raise
    finally:
        runtime._provider_active_runs.discard(run.id)
    diagnostic = result.cache_diagnostic
    if projection.compacted:
        diagnostic.pop("warning", None)
        diagnostic["comparison"] = "compaction"
        diagnostic["reason"] = projection.checkpoint_reason
    if diagnostic and diagnostic.get("comparison") not in {None, "append", "first-observation"}:
        # Content-free: kinds and counts only, so intended and unexpected breaks are distinguishable.
        logger.info("Provider prefix changed: comparison=%s reason=%s matchingItems=%s previousKind=%s currentKind=%s",
                    diagnostic["comparison"], diagnostic.get("reason"), diagnostic.get("matchingHistoryItems"),
                    diagnostic.get("previousItemKind"), diagnostic.get("currentItemKind"))
    if diagnostic and diagnostic.get("warning") == "low-cache-reuse":
        logger.warning("Low provider cache reuse: comparison=%s matchingItems=%d",
                       diagnostic["comparison"], diagnostic["matchingHistoryItems"])
    if await runtime._await_continuations(run.id):
        await runtime._resume_continuation(db, run, visible_response)
        return None
    if hold_response and not result.content.strip():
        result.content = "".join(held_text)
    return ModelTurn(
        result, started_at, max(0, round((time.monotonic() - started_at) * 1_000)),
        timing, streamed_reasoning, diagnostics_active,
    )


async def persist_model_response(
    runtime,
    db: AsyncSession,
    run: AgentRun,
    session: ChatSession,
    visible_response: _VisibleResponse,
    *,
    result: ProviderResult,
    calls: list[ToolCall],
    serialized_calls: list[dict[str, Any]] | None,
    content: str,
    trust_level: TrustLevel,
    memory_write_pending: bool,
    openscad_render_pending: bool,
    openscad_source_review_pending: tuple[str, str] | None,
    rejected_batch_code: str | None,
    rejected_final_response: bool,
    completion_cause: str | None,
    model_selection: dict[str, str | bool],
    performance: dict[str, Any],
    memory_overview_runtime_state: dict[str, Any] | None,
    streamed_reasoning_state: dict[str, Any],
    research_used: bool,
    research_sources: dict[str, str],
    research_source_titles: dict[str, str],
    hold_response: bool,
    chat_usage_sample: dict | None = None,
) -> tuple[Message, bool]:
    starts_memory_workflow = any(
        call.name == "memory_write"
        or (call.name == "memory_retrieve" and call.arguments.get("purpose") == "write")
        for call in calls
    )
    hide_tool_round = (
        memory_write_pending or openscad_render_pending
        or openscad_source_review_pending is not None or starts_memory_workflow
        or bool(rejected_batch_code)
    )
    message_warnings = list(visible_response.warnings)
    if completion_cause is not None:
        message_warnings.append(completion_cause)
    provider_data = run_support._safe_provider_data(result.provider_data, calls)
    provider_data.pop("output_budget", None)
    if hide_tool_round:
        provider_data = run_support._hidden_tool_round_provider_data(provider_data)
    if result.usage:
        provider_data["usage"] = result.usage
    if result.finish_reason:
        provider_data["finish_reason"] = result.finish_reason
    runtime_state = provider_data.get("_matoloop")
    if not isinstance(runtime_state, dict):
        runtime_state = {}
    provider_data["_matoloop"] = {
        **runtime_state,
        **({'chatUsageSample': chat_usage_sample} if chat_usage_sample else {}),
        **run_support._run_metadata(run),
        "modelSelection": model_selection,
        **({"dispatchedToolCallIds": routed_ids} if (routed_ids := [call.id for call in calls if call.via_dispatch]) else {}),
        **({"completionCause": completion_cause} if completion_cause else {}),
        "performance": performance,
        **({"warnings": message_warnings} if message_warnings else {}),
        **({"continuationSegment": True} if not calls and has_children(run.id) else {}),
    }
    if memory_overview_runtime_state is not None:
        provider_data["_matoloop"] = {
            **provider_data["_matoloop"], "memoryOverview": memory_overview_runtime_state,
        }
    public_reasoning = (
        None if hide_tool_round else run_support._public_reasoning_payload(result.reasoning)
    )
    streamed_reasoning = streamed_reasoning_state["text"]
    if not hide_tool_round and public_reasoning is None and streamed_reasoning:
        public_reasoning = run_support._public_reasoning_payload(PublicReasoning(
            text=streamed_reasoning, kind=streamed_reasoning_state["kind"],
        ))
    public_research = None
    if not calls:
        public_research = _research_snapshot(
            policy=WebSearchPolicy(session.web_search_policy).value, used=research_used,
            content=content, sources=research_sources, titles=research_source_titles,
        )
        provider_data["_matoloop"] = {
            **provider_data["_matoloop"], "research": public_research,
        }
    assistant = Message(
        session_id=session.id, role="assistant",
        content="" if hide_tool_round else content,
        model_name=run.model_name, trust_level=trust_level.value,
        tool_calls=serialized_calls, provider_data=provider_data,
        public_reasoning=public_reasoning, created_at=datetime.now(UTC),
    )
    db.add(assistant)
    await db.flush()
    if not calls and not has_children(run.id):
        run.result_message_id = assistant.id
        await runtime._finalize_run_files(db, run, tolerate_conflict=rejected_final_response)
    await EpisodeIndexService.enqueue(db, assistant)
    await db.commit()
    if not calls and await runtime._await_continuations(run.id):
        metadata = (assistant.provider_data or {}).get("_matoloop", {})
        assistant.provider_data = {
            **(assistant.provider_data or {}),
            "_matoloop": {**metadata, "continuationSegment": True},
        }
        await db.commit()
        await run_events.publish(run.id, {
            "type": "message.updated", "messageId": str(assistant.id),
        })
        visible_response.reset()
        await runtime._resume_continuation(db, run, visible_response)
        return assistant, True
    if not calls and not has_children(run.id):
        runtime._cancellable_runs.discard(run.id)
    visible_response.reset()
    if hold_response and not calls and assistant.content:
        for offset in range(0, len(assistant.content), GATED_DELTA_CHARACTERS):
            await run_events.publish(run.id, {
                "type": "message.delta",
                "delta": assistant.content[offset:offset + GATED_DELTA_CHARACTERS],
            })
    if public_reasoning:
        reasoning_label = reasoning_activity_label(public_reasoning)
        if reasoning_label == "Nachdenken" and streamed_reasoning_state["summaryLabel"]:
            reasoning_label = streamed_reasoning_state["summaryLabel"]
        await run_events.publish(run.id, {
            "type": "reasoning.updated", "reasoning": public_reasoning,
            "activityLabel": reasoning_label,
        })
    await run_events.publish(run.id, {
        "type": "message.completed",
        "message": {
            "id": str(assistant.id), "role": "assistant", "content": assistant.content,
            "createdAt": assistant.created_at.isoformat(),
            "modelName": assistant.model_name, "truncated": False,
            "modelSelection": model_selection,
            "generationStatus": assistant.generation_status,
            **tool_calls_payload(assistant, compact=True), "reasoning": public_reasoning,
            "research": public_research, "warnings": message_warnings,
            "runId": str(run.id),
            "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
            "continuationSegment": provider_data["_matoloop"].get("continuationSegment", False),
        },
    })
    return assistant, False

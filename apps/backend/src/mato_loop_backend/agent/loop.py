from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

import mato_loop_backend.agent.run_support as agent_run_support
from mato_loop_backend.agent.adaptive import apply_run_target
from mato_loop_backend.agent.context import (
    context_breakdown,
    freeze_turn_context,
    input_limits,
    latest_checkpoint,
    load_context_bodies,
    load_missing_attachments,
)
from mato_loop_backend.agent.media_model_helpers import media_model_handlers
from mato_loop_backend.agent.memory_context import prepare_memory_context
from mato_loop_backend.agent.model_turn import (
    ProviderContextRejected,
    complete_model_turn,
    persist_model_response,
)
from mato_loop_backend.agent.noninteractive import noninteractive_policy
from mato_loop_backend.agent.pdf_attachments import prepare_pdf_attachments
from mato_loop_backend.agent.projection import ContextError, ToolPreviewCache, message_dict
from mato_loop_backend.agent.prompts import (
    RESEARCH_CITATION_HINT,
    agent_profile_runtime_instructions,
    computer_runtime_prompt,
    general_system_prompt,
    profile_tool_context,
    tool_budget_prompt,
    tool_guidance_prompt,
)
from mato_loop_backend.agent.repository_instructions import (
    RepositoryReadCache,
    repository_instructions_prompt,
)
from mato_loop_backend.agent.run_contracts import AgentRunError, _VisibleResponse
from mato_loop_backend.agent.run_support import (
    _OPENSCAD_FENCE_PATTERN,
    _OUTPUT_LIMIT_REASONS,
    EMPTY_RESPONSE_RETRIES,
    REQUIRED_MEMORY_WRITE_RETRIES,
    REQUIRED_OPENSCAD_RENDER_RETRIES,
    REQUIRED_OPENSCAD_SOURCE_REVIEW_RETRIES,
    TRUNCATED_TOOL_BATCH_RETRIES,
    logger,
)
from mato_loop_backend.agent.run_timing import run_timing_payload, transition_run_status
from mato_loop_backend.agent.session_context import prepare_session_contexts
from mato_loop_backend.agent.session_secrets import session_secrets
from mato_loop_backend.agent.session_settings import apply_run_session_settings
from mato_loop_backend.agent.shell_job_delivery import (
    deliver_round,
    has_pending_shell_result,
    is_shell_continuation,
)
from mato_loop_backend.agent.skill_context import prepare_skill_context
from mato_loop_backend.agent.subagents import (
    apply_delegated_continuation,
    apply_delegation_ceiling,
    delegation_snapshot,
    deliver_updates,
    has_children,
    integration_ceiling_ids,
    stop_children_waiting_for_instruction,
    wait_for_children,
)
from mato_loop_backend.agent.tool_round import execute_tool_batch
from mato_loop_backend.agent.turn_context import build_turn_context
from mato_loop_backend.agent.turn_tools import select_turn_tools
from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.automations import AutomationService
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import execution_agent_connections
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.memory import policy as memory_policy
from mato_loop_backend.message_content import canonical_assistant_content
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ContextSummary,
    ExecutionAgent,
    Message,
    Project,
)
from mato_loop_backend.privacy import ProtectionCache, shared_protection_cache
from mato_loop_backend.providers.adapters import native_modalities
from mato_loop_backend.providers.base import ProviderTurnState, ToolCall, select_provider_media
from mato_loop_backend.providers.output_budget import document_input_tokens, fitting_documents
from mato_loop_backend.providers.reasoning import reasoning_profile
from mato_loop_backend.providers.service import ProviderService, UnresolvedToolPlaceholder
from mato_loop_backend.providers.token_counting import ChatUsageSample
from mato_loop_backend.sessions.state import is_session_deleted
from mato_loop_backend.settings import (
    AgentProfileUnavailable,
    SettingsStore,
    UserProfileSettings,
    apply_session_ai,
    effective_model_pseudonymization,
    effective_model_trust,
    load_agent_profile,
    load_agent_profile_tools,
    load_effective_agent_identity,
    load_effective_ai,
    load_effective_integrations,
)
from mato_loop_backend.settings.effective import filter_agent_profile_integrations
from mato_loop_backend.settings.language import preferred_language
from mato_loop_backend.settings.models import ReasoningEffort, TrustLevel
from mato_loop_backend.skills import RunSkillState, SkillService
from mato_loop_backend.tools.contracts import ToolResult
from mato_loop_backend.tools.discovery import CALL_TOOL, expire_discoveries, resolve_dispatched_call
from mato_loop_backend.tools.display import tool_display
from mato_loop_backend.tools.secrets import available_secret_references
from mato_loop_backend.user_profile import user_profile_content_hashes, user_profile_runtime_payload
from mato_loop_backend.web.access import webfetch_available
from mato_loop_backend.web.providers import provider_key as webfetch_provider_key

_EMPTY_RESPONSE_REPAIR_HINT = (
    "The previous model turn returned neither assistant text nor a tool call. Continue the "
    "latest user request now with either a valid tool call or a non-empty final answer."
)
_SIMULATED_TOOL_CALL_REPAIR_HINT = (
    "Your previous reply printed a tool call as text. It was not executed. "
    "If the current user request still needs an action, call the available tool directly before replying. "
    "Otherwise, answer without printing a tool call."
)
_PRIVACY_TOOL_REPAIR_NOTICE = "privacy.toolCallRepairing"
_PRIVACY_TOOL_REPAIR_HINT = (
    "Your last tool-call batch was not executed because a privacy placeholder could not be resolved. "
    "Regenerate the needed calls using only values or unchanged placeholders from the current context. "
    "Do not guess missing values."
)
_TOOL_REPAIR_FINALIZATION_HINT = (
    "Tool execution stopped after repeated calls. Do not call tools. Report confirmed results "
    "and state what was not completed. Return a user-facing answer, not simulated tool calls."
)


def _last_chat_usage_sample(records: list[Message]) -> ChatUsageSample | None:
    # Assistant messages without reported usage (for example an interrupted run) do not erase earlier samples.
    for item in reversed(records):
        if item.role == "assistant":
            sample = ChatUsageSample.restore((item.provider_data or {}).get("_matoloop", {}).get("chatUsageSample"))
            if sample is not None:
                return sample
    return None


async def execute_loop_body(
    cls,
    db: AsyncSession,
    run: AgentRun,
    visible_response: _VisibleResponse | None,
    one_time_secrets: dict[UUID, str],
) -> None:
    run_secret_refs: dict[str, str] = {}
    visible_response = visible_response or _VisibleResponse()
    chat_session = await db.get(ChatSession, run.session_id)
    if chat_session is None:
        raise AgentRunError("session.notFound")
    noninteractive = noninteractive_policy(run)
    apply_run_session_settings(chat_session, run)
    diagnostics_active = getattr(run, "_diagnostics_active", False) is True
    delegated = chat_session.parent_session_id is not None
    ceiling = await delegation_snapshot(db, run, chat_session)
    project = (
        await db.get(Project, chat_session.project_id)
        if chat_session.project_id is not None
        else None
    )
    project_name = project.name if project is not None else None
    project_instructions = project.instructions if project is not None else ""
    await cls._ensure_user_active(db, chat_session.user_id)
    ai_settings = await load_effective_ai(db, chat_session.user_id)
    response_language = await preferred_language(db, chat_session.user_id) if not delegated else None
    skills = await SkillService.list(db, chat_session.user_id) if noninteractive is None else []
    skill_state = RunSkillState.from_skills(skills)
    agent_profile_id = run.agent_profile_id or chat_session.agent_profile_id
    from mato_loop_backend.settings.effective import session_agent_allowed

    if not session_agent_allowed(chat_session, agent_profile_id):
        raise AgentRunError("agentProfile.selectedUnavailable")
    try:
        prompt_agent_profile = await load_agent_profile(
            db, chat_session.user_id, agent_profile_id
        )
    except AgentProfileUnavailable as exc:
        raise AgentRunError("agentProfile.selectedUnavailable") from exc
    ai_settings = apply_session_ai(ai_settings, chat_session, agent_profile_id)
    model_id = run.model_config_id or ai_settings.default_model_id
    model = agent_run_support._model_for_id(ai_settings, model_id)
    if model is None:
        raise AgentRunError("session.modelUnavailable")
    if not model.supports_tools and noninteractive is None:
        raise AgentRunError("session.modelToolsUnavailable")
    provider = agent_run_support._provider_for_model(ai_settings, model)
    if provider is None or provider.adapter_type == "adaptive":
        raise AgentRunError("provider.notFound")
    model_reasoning_profile = reasoning_profile(
        model.model_id, model.discovery_metadata
    )
    can_disable_reasoning = (
        model_reasoning_profile is not None
        and ReasoningEffort.NONE in model_reasoning_profile.options
    )
    model_trust_level = TrustLevel(
        run.trust_level or effective_model_trust(provider, model).value
    )
    agent_identity = await load_effective_agent_identity(
        db, chat_session.user_id, prompt_agent_profile
    )
    input_message = await cls._input_message(db, run)
    input_metadata = (input_message.provider_data or {}).get("_matoloop", {}) if input_message else {}
    shell_continuation = is_shell_continuation(run, input_message)
    preserve_user_turn = shell_continuation
    budgets = input_metadata.get("maxToolCallsByRun", {})
    tool_call_limit = budgets.get(
        str(run.id), input_metadata.get(
            "maxToolCalls", prompt_agent_profile.max_tool_calls if prompt_agent_profile is not None and not delegated else 25
        )
    )
    if tool_call_limit is not None and (type(tool_call_limit) is not int or tool_call_limit < 1):
        raise AgentRunError("agent.toolCallLimitReached")
    if input_message is not None and str(run.id) not in budgets:
        agent_run_support._snapshot_tool_call_limit(input_message, run.id, tool_call_limit)
        run.input_message_id = input_message.id
        await db.commit()
    model_protection = (
        run.pseudonymization_enabled
        if run.pseudonymization_enabled is not None
        else effective_model_pseudonymization(provider, model)
    )
    run_pseudonymization_enabled = model_protection or input_metadata.get("voiceProtection") is True

    memory_state: memory_policy.EffectiveMemory | None = None

    model_requests = 0

    def count_helper_request() -> None:
        nonlocal model_requests
        model_requests += 1

    def next_helper_request() -> int:
        return model_requests + 1
    empty_response_retries = 0
    simulated_tool_call_repair_used = False
    privacy_repair_used = False
    model_repair_hint: str | None = None
    voice_repair_used = False
    privacy_repair_notice_pending = False
    openscad_render_pending = False
    openscad_render_retries = 0
    openscad_pending_paths: set[tuple[str, str]] = set()
    openscad_source_review_pending: tuple[str, str] | None = None
    openscad_source_review_retries = 0
    memory_write_pending = False
    memory_write_retries = 0
    memory_write_outcome: str | None = None
    research_sources: dict[str, str] = {}
    research_source_titles: dict[str, str] = {}
    research_used = False
    research_tool_calls_used = 0
    successful_research_calls: dict[str, dict[str, Any]] = {}
    tool_calls_used = 0
    failed_tool_call_signatures: dict[str, str] = {}
    failed_tool_call_details: dict[str, tuple[str, str | None, str | None]] = {}
    repeat_notice_rounds: dict[str, int] = {}
    retried_transient_reads: set[str] = set()
    pending_tool_repairs: dict[str, Message] = {}
    budget_finalization = False
    tool_repair_finalization = False
    truncated_tool_batches = 0
    pseudonymization_key = (
        CredentialCipher().derive_key(
            b"matoloop:privacy-session:v1\0" + chat_session.user_id.bytes + chat_session.id.bytes
        ) if run_pseudonymization_enabled else secrets.token_bytes(32)
    )
    pseudonymization_cache = ProtectionCache() if noninteractive else shared_protection_cache()
    session_read_cursors: dict[UUID, UUID | None] = {}
    repository_read_cache: RepositoryReadCache = {}
    preview_cache: ToolPreviewCache = {}
    pdf_context: dict[str, dict] = {}
    pdf_prepared = False
    continuation_context_stale = False
    provider_turn_state = ProviderTurnState()
    provider_turn_message_id = None
    sent_order: tuple[UUID, ...] = ()
    canonical_records = None
    overflow_recovery_used = False
    force_checkpoint = False

    async def discard_model_response(*, retry_hint: str | None = None) -> None:
        nonlocal model_repair_hint
        model_repair_hint = retry_hint
        had_draft = bool(visible_response.content_parts or visible_response.reasoning or visible_response.warnings)
        visible_response.reset()
        if had_draft:
            await run_events.publish(run.id, {"type": "message.continued"})

    last_tool_result_at: float | None = None
    while True:
        continuation_received = await cls._await_continuations(run.id)
        if continuation_received:
            force_checkpoint = False
            preserve_user_turn = False
            if run.status == "waiting_input":
                transition_run_status(run, "running")
                await db.commit()
                await run_events.publish(run.id, {"type": "run.timing", "runId": str(run.id), **run_timing_payload(run)})
            await cls._transcribe_continuation_messages(db, run)
        if continuation_received or continuation_context_stale:
            model_repair_hint = None
            privacy_repair_notice_pending = False
            tool_repair_finalization = False
            if delegated:
                changed = await apply_delegated_continuation(cls, db, run, chat_session)
                ceiling = await delegation_snapshot(db, run, chat_session)
            else:
                changed = await cls._apply_continuation_profile(db, run)
            if changed:
                if input_message is not None:
                    input_metadata = (input_message.provider_data or {}).get("_matoloop", {})
                agent_profile_id = run.agent_profile_id
                prompt_agent_profile = await load_agent_profile(db, chat_session.user_id, agent_profile_id)
                ai_settings = apply_session_ai(await load_effective_ai(db, chat_session.user_id), chat_session, agent_profile_id)
                model = agent_run_support._model_for_id(ai_settings, run.model_config_id)
                provider = agent_run_support._provider_for_model(ai_settings, model) if model else None
                if provider is None or not model.supports_tools:
                    raise AgentRunError("session.modelUnavailable")
                model_trust_level = TrustLevel(run.trust_level)
                model_protection = run.pseudonymization_enabled
                run_pseudonymization_enabled = model_protection or input_metadata.get("voiceProtection") is True
                model_reasoning_profile = reasoning_profile(model.model_id, model.discovery_metadata)
                can_disable_reasoning = model_reasoning_profile is not None and ReasoningEffort.NONE in model_reasoning_profile.options
                agent_identity = await load_effective_agent_identity(db, chat_session.user_id, prompt_agent_profile)
                pseudonymization_key = CredentialCipher().derive_key(
                    b"matoloop:privacy-session:v1\0" + chat_session.user_id.bytes + chat_session.id.bytes
                ) if run_pseudonymization_enabled else secrets.token_bytes(32)
                if not delegated:
                    tool_call_limit = prompt_agent_profile.max_tool_calls
                budget_finalization = tool_call_limit is not None and tool_calls_used >= tool_call_limit
                provider_turn_state = ProviderTurnState()
            repository_read_cache.clear()
            preview_cache.clear()
            if project is not None:
                await db.refresh(project)
            continuation_context_stale = False
        await deliver_updates(db, run, chat_session)
        tool_budget_exhausted = budget_finalization or (
            tool_call_limit is not None and tool_calls_used >= tool_call_limit
        )
        tool_execution_stopped = tool_budget_exhausted or tool_repair_finalization
        if tool_budget_exhausted:
            memory_write_pending = False
            openscad_render_pending = False
            openscad_source_review_pending = None
        await cls._ensure_user_active(db, chat_session.user_id)
        context_started_at = time.monotonic()
        await agent_run_support._publish_run_phase(
            run.id,
            "preparing_context",
            modelRequest=model_requests + 1,
        )
        await db.refresh(chat_session)
        apply_run_session_settings(chat_session, run)
        selected_execution_agent = (
            await db.get(ExecutionAgent, run.execution_agent_id, populate_existing=True)
            if run.execution_agent_id is not None else None
        )
        if not isinstance(selected_execution_agent, ExecutionAgent) or (
            selected_execution_agent.user_id != chat_session.user_id
            or selected_execution_agent.revoked_at is not None
        ):
            selected_execution_agent = None
        ai_settings = apply_session_ai(
            await load_effective_ai(db, chat_session.user_id),
            chat_session, agent_profile_id,
        )
        apply_run_target(ai_settings, run, input_metadata)
        shell_delivery_allowed = False
        if shell_continuation or run.execution_agent_id is not None and not delegated and not run.automation_origin:
            current_model = agent_run_support._model_for_id(ai_settings, run.model_config_id or ai_settings.default_model_id)
            current_provider = agent_run_support._provider_for_model(ai_settings, current_model) if current_model else None
            shell_delivery_allowed = (
                current_provider is not None and current_model is not None
                and (chat_session.trust_level != TrustLevel.PUBLIC.value or model_trust_level == TrustLevel.PUBLIC)
            )
            if not shell_delivery_allowed and shell_continuation:
                raise AgentRunError("session.queueContextChanged")
            if shell_delivery_allowed:
                await deliver_round(db, chat_session, run)
                apply_run_session_settings(chat_session, run)
        runtime_settings, instance_limits, memory_settings = await SettingsStore.load_turn_settings(db, chat_session.user_id)
        integration_settings = await load_effective_integrations(
            db, chat_session.user_id
        )
        try:
            tool_settings, _active_agent_profile = await load_agent_profile_tools(
                db,
                chat_session.user_id,
                agent_profile_id,
                model_trust_level,
                integrations=integration_settings,
            )
        except AgentProfileUnavailable as exc:
            raise AgentRunError("agentProfile.selectedUnavailable") from exc
        tool_settings = apply_delegation_ceiling(tool_settings, ceiling)
        user_profile = await SettingsStore.load(db, UserProfileSettings, user_id=chat_session.user_id)
        user_profile_payload = user_profile_runtime_payload(user_profile, model_trust_level)
        excluded_memory_content_hashes = user_profile_content_hashes(user_profile)
        configured_webfetch_provider = webfetch_provider_key(integration_settings)
        integration_settings = filter_agent_profile_integrations(
            integration_settings, _active_agent_profile, allowed_ids=integration_ceiling_ids(ceiling)
        )
        web_fetch_enabled = webfetch_available(tool_settings)
        current_model = agent_run_support._model_for_id(ai_settings, model.id)
        current_provider = agent_run_support._provider_for_model(ai_settings, current_model) if current_model else None
        current_model_matches = (current_provider is not None and current_model is not None
                                 and current_provider.id == provider.id
                                 and effective_model_trust(current_provider, current_model) == model_trust_level)
        if (delegated or input_metadata.get("adaptive")) and (
            not current_model_matches or current_model.model_id != model.model_id
            or effective_model_pseudonymization(current_provider, current_model) != model_protection
        ):
            raise AgentRunError("session.queueContextChanged")
        memory_state = memory_policy.effective_memory(
            chat_session, memory_settings, current_provider if current_model_matches else None, current_model,
        )
        if delegated:
            memory_state = memory_policy.EffectiveMemory(False, False, False)
        history_started = time.monotonic()
        history_cpu = time.thread_time()
        records = await cls._records(db, chat_session.id, for_context=True, previous=canonical_records)
        history_loaded = time.monotonic()
        history_cpu = time.thread_time() - history_cpu
        canonical_records = records
        review_context = ""
        from mato_loop_backend.agent.interaction_context import (
            interaction_context,
            is_current_user_record,
            run_records,
        )
        from mato_loop_backend.agent.session_execution import session_runs

        other_runs = {str(key) for key in session_runs(chat_session.id) if key != run.id} if not delegated else set()
        if not delegated:
            records = run_records(records, run, sent_order, other_runs=other_runs)
        history_processed = time.monotonic()
        context_timings = {
            "settingsAndHistoryMs": round((history_processed - context_started_at) * 1000),
            "settingsMs": round((history_started - context_started_at) * 1000),
            "historyLoadMs": round((history_loaded - history_started) * 1000),
            "historyLoadThreadCpuMs": round(history_cpu * 1000),
            "historyProcessingMs": round((history_processed - history_loaded) * 1000),
            "historyRecordCount": len(canonical_records),
        }
        current_user = next((item for item in reversed(records) if is_current_user_record(item)), None)
        if current_user is not None and current_user.id != provider_turn_message_id:
            voice_repair_used = False
            provider_turn_state = ProviderTurnState()
            repository_read_cache.clear()
            preview_cache.clear()
            provider_turn_state.chat_usage = _last_chat_usage_sample(records)
            pdf_context = {}
            pdf_prepared = False
            provider_turn_message_id = current_user.id
        turn_metadata: dict[UUID, dict] = {}
        live_voice = False
        if current_user is not None and not preserve_user_turn:
            metadata = (current_user.provider_data or {}).get("_matoloop", {})
            live_voice = not delegated and metadata.get("voice") is True
            if "turnWorkspace" not in metadata:
                workspace = {"executionAgentId": str(run.execution_agent_id) if run.execution_agent_id else None,
                             "currentDirectory": run.current_directory_snapshot}
                previous_user = next((item for item in reversed(records)
                                      if item.role == "user" and item.id != current_user.id), None)
                previous_workspace = ((previous_user.provider_data or {}).get("_matoloop", {}).get("turnWorkspace", {}).get("binding")
                                      if previous_user is not None else None)
                turn_metadata.setdefault(current_user.id, {})["turnWorkspace"] = {"binding": workspace, "runId": str(run.id),
                                           "changed": previous_workspace is not None and previous_workspace != workspace,
                                           "label": selected_execution_agent.display_name if selected_execution_agent else None}
        summary_boundary = 0
        if any((item.provider_data or {}).get("_matoloop", {}).get("toolDiscovery") for item in records):
            covered_id = await db.scalar(latest_checkpoint(chat_session.id).with_only_columns(ContextSummary.covered_through_message_id))
            if covered_id is not None:
                summary_boundary = next((i + 1 for i, item in enumerate(records) if item.id == covered_id), 0)
        root_files = RootFileService(
            chat_session.id,
            run_id=run.id,
            project_id=chat_session.project_id,
            user_id=chat_session.user_id,
            user_quota_bytes=instance_limits.user_quota_bytes,
            max_editable_text_bytes=instance_limits.max_editable_text_bytes,
        )
        session_context_authorize = partial(
            cls._authorize, db, run, chat_session,
            ToolCall(id=f"session-context:{run.id}", name="session_state", arguments={"operation": "read"}),
            root_files=root_files, check_only=True,
        )
        session_contexts = await prepare_session_contexts(
            db, chat_session, records, run_id=run.id, profile=_active_agent_profile,
            trust_level=model_trust_level, authorize=session_context_authorize, turn_metadata=turn_metadata,
        )
        if other_runs:
            records, review_context = await interaction_context(db, chat_session, run, records)
        memory_started = time.monotonic()
        memory_turn = await prepare_memory_context(
            db, chat_session, records,
            model=model,
            trust_level=model_trust_level,
            memory_state=memory_state,
            settings=memory_settings,
            runtime_settings=runtime_settings,
            excluded_content_hashes=excluded_memory_content_hashes,
            embedding_enabled=lambda: get_runtime_config().embedding_enabled,
            timings=context_timings,
            known_names=(
                *((project.name,) if project is not None else ()),
                *(item.name for item in integration_settings.instances if item.enabled),
            ),
        )
        memory_overview_prefetched = memory_turn.overview_prefetched
        context_timings["memoryMs"] = round((time.monotonic() - memory_started) * 1000)
        memory_overview_runtime_state = memory_turn.overview_runtime_state
        tools_started = time.monotonic()
        turn_tools = select_turn_tools(
            run, chat_session,
            model=model, ai_settings=ai_settings, tool_settings=tool_settings,
            integration_settings=integration_settings, project=project,
            skill_state=skill_state,
            active_profile=_active_agent_profile, ceiling=ceiling, live_voice=live_voice,
            delegated=delegated, memory_read_enabled=memory_state.read_enabled,
            memory_write_enabled=memory_state.write_enabled,
            web_fetch_enabled=web_fetch_enabled,
            memory_write_pending=memory_write_pending,
            source_review_pending=openscad_source_review_pending,
            render_pending=openscad_render_pending,
            configured_webfetch_provider=configured_webfetch_provider,
            tool_budget_exhausted=tool_budget_exhausted,
            end_turn_available=(
                shell_delivery_allowed and not tool_execution_stopped and not memory_write_pending and not openscad_render_pending
                and openscad_source_review_pending is None and not has_children(run.id)
                and run.execution_agent_id is not None and chat_session.session_type == "chat"
                and chat_session.parent_session_id is None and run.parent_run_id is None and not run.automation_origin
                and await has_pending_shell_result(db, run, records)
            ),
            remaining_tool_calls=(None if tool_call_limit is None else max(0, tool_call_limit - tool_calls_used)),
            discovery_records=records[summary_boundary:],
            covered_records=records[:summary_boundary],
            noninteractive=noninteractive,
        )
        integration_settings = turn_tools.integration_settings
        execution_client = turn_tools.execution_client
        effective_toolset = turn_tools.toolset
        schemas = turn_tools.schemas
        offered_tool_names = turn_tools.offered_names
        effective_tool_count = turn_tools.effective_count
        tool_schema_tokens = turn_tools.schema_tokens
        inactive_capability_groups = turn_tools.inactive_groups
        load_skill_results = partial(
            prepare_skill_context,
            db, records, run_id=run.id, user_id=chat_session.user_id, root_files=root_files,
            state=skill_state, trust=model_trust_level,
            authorize=partial(cls._authorize, db, run, chat_session, root_files=root_files, check_only=True),
            can_load="load_skill" in turn_tools.available_names,
            can_read="read" in turn_tools.available_names,
            can_read_skill_file="read_skill_file" in turn_tools.available_names,
            reuse_history=not delegated and chat_session.session_type == "chat" and not run.automation_origin,
            computer_id=selected_execution_agent.id if selected_execution_agent is not None else None,
        )
        context_timings["toolSelectionMs"] = round((time.monotonic() - tools_started) * 1000)
        repository_context_loader = None
        repository_entries = None
        repository_authorize_block = None
        if (_active_agent_profile is not None and _active_agent_profile.repository_instructions_enabled
                and tool_settings.tool_availability.get("read", True)
                and selected_execution_agent is not None and execution_client is not None
                and execution_client.supports("filesystem.stat") and execution_client.supports("filesystem.read")):
            repository_entries = {}
            repository_authorize_block = partial(
                cls._repository_instruction_authorizer, db, run, chat_session,
                ToolCall(id=f"repository-instructions:{run.id}", name="read",
                         arguments={"root": "computer", "path": "AGENTS.md"}),
                root_files=root_files,
            )
            repository_context_loader = partial(
                repository_instructions_prompt,
                execution_client, records, authorize_block=repository_authorize_block,
                checked_entries=repository_entries,
                discovery_scope=(chat_session.user_id, chat_session.id),
                before_remote_io=db.commit,
                read_cache=repository_read_cache,
                timings=context_timings,
            )
        connected = selected_execution_agent is not None and execution_agent_connections.is_connected(
            selected_execution_agent.id,
        )
        main_chat = (current_user is not None and not delegated and not run.automation_origin
                              and chat_session.session_type == "chat" and chat_session.parent_session_id is None)
        def workspace_snapshot(record: Message, staged=turn_metadata) -> dict:
            return (staged.get(record.id, {}).get("turnWorkspace")
                    or (record.provider_data or {}).get("_matoloop", {}).get("turnWorkspace", {}))

        current_workspace = workspace_snapshot(current_user) if current_user is not None else {}
        separate_selection = (main_chat and selected_execution_agent is not None
            and current_workspace.get("binding") == {"executionAgentId": str(run.execution_agent_id),
                                      "currentDirectory": run.current_directory_snapshot}
            and current_workspace.get("label") == selected_execution_agent.display_name)
        if main_chat:
            # The saved selection describes a turn, not a live computer binding.
            for record in records:
                if record.role != "user":
                    continue
                snapshot = workspace_snapshot(record)
                workspace = snapshot.get("binding") or {}
                try:
                    agent_id = UUID(workspace["executionAgentId"])
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
                if (label := snapshot.get("label")) is None:
                    continue
                selection = json.dumps({"executionAgentId": str(agent_id), "currentDirectory": workspace.get("currentDirectory"),
                                        "name": label}, ensure_ascii=False, sort_keys=True)
                saved = session_contexts.get(record.id, "")
                session_contexts[record.id] = {
                    **(saved if isinstance(saved, dict) else {"session": saved} if saved else {}),
                    "selection": selection,
                    **({"workspaceChanged": "yes"} if snapshot.get("changed") else {}),
                }
        computer_context = computer_runtime_prompt(
            chat_session.id,
            execution_agent_id=run.execution_agent_id,
            execution_agent_name=selected_execution_agent.display_name if selected_execution_agent else None,
            execution_agent_platform=selected_execution_agent.platform if selected_execution_agent else None,
            execution_agent_connected=connected,
            execution_agent_system_info=(execution_agent_connections.system_info(selected_execution_agent.id)
                                         if connected else None),
            temporary_files_enabled=None,
            separate_selection=separate_selection,
            current_directory=run.current_directory_snapshot,
            coding_workspace=chat_session.coding_workspace if not delegated else None,
        )
        inactive_workflow_tools = {s["name"] for s in schemas} - offered_tool_names
        disabled_hint = ("Currently unavailable; do not call: " + ", ".join(sorted(inactive_workflow_tools))
                         if inactive_workflow_tools else "")
        # Snapshot only host policy descriptions; never persist live references, paths or computer data here.
        turn_profile = agent_profile_runtime_instructions(
            _active_agent_profile, model_id=model.model_id, delegated=delegated,
        )
        profile_update = ""
        profile_anchor = input_message if preserve_user_turn else current_user
        if profile_anchor is not None:
            turn_profile = "\n\n".join(filter(None, (turn_profile,
                profile_tool_context((), tool_call_limit if model.supports_tools else None),
                "Profile permits temporary file writes: " + ("yes" if tool_settings._temporary_files_enabled else "no"))))
            metadata = (profile_anchor.provider_data or {}).get("_matoloop", {})
            if "agentProfileInstructions" not in metadata:
                turn_metadata.setdefault(profile_anchor.id, {})["agentProfileInstructions"] = turn_profile
            elif metadata["agentProfileInstructions"] != turn_profile:
                profile_update = (
                    "Current agent profile instructions replace the saved turn reminder while this update applies. "
                    "Host rules and permission limits remain binding:\n" + turn_profile
                )
        replay_binding = ProviderService.context_destination(
            provider, model_trust_level, run_pseudonymization_enabled,
        )
        host_context: dict[str, str] = {}
        tool_context_parts: list[str] = []
        system_prompt = general_system_prompt(
            chat_session,
            host_context=host_context,
            tool_context_parts=tool_context_parts,
            model_trust_level=model_trust_level,
            plain_text=bool(noninteractive and noninteractive.plain_text),
            live_voice=live_voice,
            delegated=delegated,
            agent_identity=agent_identity,
            persona=agent_identity.persona,
            agent_profile=prompt_agent_profile,
            # Noninteractive workflows define their own output language.
            response_language=None if noninteractive else response_language,
            project_name=project_name,
            project_instructions=project_instructions,
            project_execution_agent_id=project.default_execution_agent_id if project is not None else None,
            project_directory=project.default_current_directory if project is not None else None,
            memory_overview_prefetched=memory_overview_prefetched,
            openscad_render_pending=openscad_render_pending,
            openscad_source_review_pending=openscad_source_review_pending,
            memory_write_pending=memory_write_pending,
            memory_write_outcome=memory_write_outcome,
            offered_tool_names=(frozenset({"task"} & offered_tool_names) if live_voice else
                                frozenset(effective_toolset.tools if effective_toolset else ()) | inactive_workflow_tools),
            tool_instructions=effective_toolset.prompt_fragments if effective_toolset and not live_voice else (),
            skill_catalog=(
                tuple(skill_state.catalog.values())
                if effective_toolset is not None
                and {"load_skill", "edit_skill"} & effective_toolset.tools.keys()
                else ()
            ),
            skill_context_enabled=not live_voice and "load_skill" in turn_tools.available_names,
            discoverable_skill_tools=(frozenset() if live_voice else
                                      frozenset({"edit_skill", "save_skill"} & turn_tools.discoverable_dispatch_names)),
            computer_switch_available=(
                {"list_execution_agents", "select_execution_agent"} <= turn_tools.available_names
            ),
            session_environment={
                **{name: {"valueRef": ref} for name, ref in run_secret_refs.items()},
                **session_secrets.prompt_entries(chat_session.id),
            },
        )
        if noninteractive:
            host_context["workflow"] = "\n\n".join(filter(None, (
                host_context.get("workflow"), noninteractive.workflow,
            )))

        if profile_update:
            host_context["runtime guidance"] = "\n\n".join(filter(None, (
                host_context.get("runtime guidance"), profile_update,
            )))
        tool_context = tool_guidance_prompt((
            *tool_context_parts, *(turn_tools.known_dispatch_toolset.prompt_fragments
                                   if turn_tools.known_dispatch_toolset and not live_voice else ()),
            profile_tool_context(inactive_capability_groups, None),
        ))
        for current_toolset in (effective_toolset, turn_tools.known_dispatch_toolset):
            if current_toolset is not None and (calendar_context := current_toolset.default_calendar_prompt()):
                host_context["calendar"] = calendar_context
                break
        round_provider = provider
        if provider.adapter_type in {"openai-codex", "github-copilot"}:
            websocket_enabled = next((
                item.websocket_enabled for item in ai_settings.providers
                if (item.id, item.owner_id, item.adapter_type)
                == (provider.id, provider.owner_id, provider.adapter_type)
            ), False)
            # Refresh only the transport preference, not the run's provider binding.
            if websocket_enabled != provider.websocket_enabled:
                round_provider = provider.model_copy(update={"websocket_enabled": websocket_enabled})
        request_options: dict[str, Any] = {
            "provider": round_provider,
            "model": model,
            "tools": schemas,
            "tool_choice": "none" if noninteractive and (tool_execution_stopped or not schemas) else "auto",
            "timeout": noninteractive.timeout if noninteractive else runtime_settings.request_timeout_seconds,
            "target_trust_level": model_trust_level,
            "pseudonymization_enabled": run_pseudonymization_enabled,
            "pseudonymization_key": pseudonymization_key,
            "pseudonymization_cache": pseudonymization_cache,
            "replay_binding": replay_binding,
            "prompt_cache_key": str(chat_session.id),
            "reasoning_effort": (
                ReasoningEffort.NONE
                if empty_response_retries > EMPTY_RESPONSE_RETRIES and can_disable_reasoning
                else ai_settings.reasoning_effort
            ),
        }

        pdf_started = time.monotonic()
        await load_missing_attachments(db, records)
        # A shell wakeup or another run's user message is not a new media request.
        media_user = current_user if (
            current_user is not None and not preserve_user_turn and (
                current_user.id == run.input_message_id
                or (current_user.provider_data or {}).get("_matoloop", {}).get("continuationRunId") == str(run.id)
            )
        ) else None
        if media_user is not None and not pdf_prepared and any(
            a.mime_type == "application/pdf" for a in media_user.attachments
        ):
            media, _ = media_model_handlers(
                db=db, run=run, session=chat_session, ai_settings=ai_settings,
                model=model, provider=provider, model_trust_level=model_trust_level,
                runtime_settings=runtime_settings, tool_settings=tool_settings,
                tool_phase={}, next_model_request=next_helper_request,
                count_model_request=count_helper_request,
            )
            # Only skip previews for PDFs that fit the current upload batch.
            await load_context_bodies(db, [media_user])
            upload_batch = select_provider_media([message_dict(media_user)], modalities=native_modalities(provider, model))
            remaining, _ = input_limits(model, runtime_settings)
            costs = {
                ref["id"]: document_input_tokens(
                    ref["page_count"] if ref["mime_type"] == "application/pdf" else 0,
                    ref["text_characters"], model.characters_per_token,
                ) for part in upload_batch if (ref := part.attachment)["kind"] == "document"
            }
            pdf_context, reload_pdf_attachments = await prepare_pdf_attachments(
                media_user, AttachmentService(settings=instance_limits),
                supports_images=media.pdf_images_enabled,
                native_pdfs=fitting_documents(costs, remaining),
                trust=model_trust_level, handler=media.pdf_vision,
            )
            pdf_prepared = True
            if reload_pdf_attachments:
                await db.refresh(media_user, attribute_names=["attachments"])
        context_timings["pdfMs"] = round((time.monotonic() - pdf_started) * 1000)
        try:
            projection, injected_memory_count, injected_episode_count = await build_turn_context(
                cls, db, run, chat_session,
                ai_settings=ai_settings,
                model=model,
                trust_level=model_trust_level,
                settings=runtime_settings,
                instance_limits=instance_limits,
                records=records,
                canonical_records=canonical_records,
                system_prompt=system_prompt,
                user_profile=None if noninteractive else user_profile_payload,
                replay_binding=replay_binding,
                computer_id=str(selected_execution_agent.id) if selected_execution_agent else None,
                pdf_context=pdf_context,
                runtime_instructions=turn_profile,
                session_contexts=session_contexts,
                load_skill_results=load_skill_results,
                host_context={
                    **host_context,
                    "computer": computer_context or "",
                    "pending review": review_context,
                    "model repair": model_repair_hint or "",
                },
                tool_context=tool_context,
                discovered_tools=None if tool_budget_exhausted or live_voice else turn_tools.discovered_tool_catalog(),
                available_dispatch_names=turn_tools.dispatch_names,
                round_context="\n\n".join(filter(None, (
                    disabled_hint,
                    _TOOL_REPAIR_FINALIZATION_HINT if tool_repair_finalization else tool_budget_prompt(
                        None if tool_call_limit is None else max(0, tool_call_limit - tool_calls_used),
                    ),
                    RESEARCH_CITATION_HINT if research_sources else None))),
                offered_tool_names=frozenset(effective_toolset.tools if effective_toolset else ()),
                memory_turn=memory_turn,
                memory_read_enabled=memory_state.read_enabled,
                request_options=request_options,
                previous_chat_usage=provider_turn_state.chat_usage,
                attachment_service=AttachmentService,
                session_automations=await AutomationService.session_definitions(db, chat_session) if not delegated and not noninteractive else None,
                repository_context_loader=repository_context_loader,
                available_secret_references=(await available_secret_references(db, chat_session, one_time_secrets)
                                             if not noninteractive else {}),
                preview_cache=preview_cache,
                force_checkpoint=force_checkpoint,
                turn_metadata=turn_metadata,
            )
        except ContextError as exc:
            if force_checkpoint or exc.code != "agent.contextWindowExceeded" or not expire_discoveries(records[summary_boundary:]):
                raise
            await db.commit()
            continue
        force_checkpoint = False
        if turn_tools.dispatch_toolset is None and projection.compacted and projection.context_summary is not None:
            boundary = next((index + 1 for index, item in enumerate(records)
                             if item.id == projection.context_summary.covered_through_message_id), 0)
            if any((item.provider_data or {}).get("_matoloop", {}).get("toolDiscovery")
                   for item in records[summary_boundary:boundary]):
                continue

        hold_response = (
            tool_execution_stopped
            or memory_write_pending
            or openscad_render_pending
        )
        model_request = model_requests + 1
        if await is_session_deleted(db, chat_session):
            raise AgentRunError("session.inTrash")

        async def freeze_context(records=records, projection=projection, turn_metadata=turn_metadata,
                                 overlapping=bool(other_runs)) -> None:
            nonlocal sent_order
            freeze_turn_context(records, projection, turn_metadata)
            await db.commit()
            if overlapping or sent_order:
                sent_order = tuple(item.id for item in records)

        try:
            if noninteractive:
                noninteractive.on_phase(None)
            route = input_metadata.get("adaptive")
            model_selection = {
                "id": str(model.id),
                "adaptive": isinstance(route, dict) and route.get("targetId") == str(model.id),
            }
            model_turn = await complete_model_turn(
                cls, db, run, chat_session, visible_response,
                model_selection=model_selection,
                projection=projection,
                model=model,
                trust_level=model_trust_level,
                request_options=request_options,
                settings=runtime_settings,
                schemas=schemas,
                model_request=model_request,
                user_message=current_user,
                hold_response=hold_response,
                provider_turn_state=provider_turn_state,
                before_transport=freeze_context,
            )
        except ProviderContextRejected:
            if overflow_recovery_used:
                raise
            overflow_recovery_used = force_checkpoint = True
            provider_turn_state.chat_usage = None
            model_requests += 1
            await discard_model_response(retry_hint=model_repair_hint)
            continue
        except UnresolvedToolPlaceholder as exc:
            if privacy_repair_used or tool_repair_finalization:
                await discard_model_response()
                raise AgentRunError("privacy.toolCallPlaceholderUnresolved") from exc
            await discard_model_response(retry_hint=_PRIVACY_TOOL_REPAIR_HINT)
            model_requests += 1
            privacy_repair_used = True
            privacy_repair_notice_pending = True
            await run_events.publish(run.id, {
                "type": "run.warning", "code": _PRIVACY_TOOL_REPAIR_NOTICE, "modelRequest": model_request,
            })
            continue
        if model_turn is None:
            continuation_context_stale = True
            continue
        overflow_recovery_used = False
        model_repair_hint = None
        result = model_turn.result
        provider_duration_ms = model_turn.duration_ms
        provider_started_at = model_turn.started_at
        tool_to_model_ms = (
            round((provider_started_at - last_tool_result_at) * 1_000)
            if last_tool_result_at is not None else None
        )
        last_tool_result_at = None
        provider_timing = model_turn.timing
        streamed_reasoning_state = model_turn.streamed_reasoning
        diagnostics_active = model_turn.diagnostics_active
        model_correlation_id = f"model:{model_requests + 1}"
        model_requests += 1
        normalized_calls = [
            ToolCall(
                id=call.id or f"call-{uuid4()}",
                name=call.name,
                arguments=call.arguments,
                arguments_status=call.arguments_status,
            )
            for call in result.tool_calls
        ]
        if noninteractive and normalized_calls:
            if not schemas or tool_execution_stopped:
                raise AgentRunError("agent.toolCallLimitReached")
            if len({call.id for call in normalized_calls}) != len(normalized_calls):
                run._noninteractive_incomplete = budget_finalization = True
                continue
        # Keep the native schema prefix and the child's permission ceiling intact.
        # Reject the entire draft before resolving call_tool or starting any part of a mixed batch.
        if live_voice and any(call.name != "task" for call in normalized_calls):
            if voice_repair_used or tool_execution_stopped:
                await discard_model_response()
                raise AgentRunError("agent.repeatedToolCall")
            voice_repair_used = True
            await discard_model_response(retry_hint=(
                "Nothing ran. In live voice only task can run. Delegate the work with task, including any skill lookup."
                if "task" in offered_tool_names else
                "Nothing ran. No delegation is available. Answer without tools and explain any limitation briefly."
            ))
            continue
        dispatch_toolset = turn_tools.dispatch_toolset
        dispatch_targets = frozenset(dispatch_toolset.tools if dispatch_toolset else ())
        rejected_dispatches: dict[int, tuple[ToolResult, str]] = {}
        for index, call in enumerate(normalized_calls):
            if call.name != CALL_TOOL:
                continue
            resolved = resolve_dispatched_call(call, dispatch_targets)
            if isinstance(resolved, ToolResult):
                # Keep rejected arguments out of persisted and live replay. Only the guard gets a digest.
                if isinstance(call.arguments, dict):
                    signature = agent_run_support._tool_call_signature(
                        call, include_reason=resolved.metadata.get("argumentsRejected") is True,
                    )
                else:
                    signature = json.dumps(call.arguments, sort_keys=True, separators=(",", ":"))
                status = call.arguments_status or "parsed"
                digest = hashlib.sha256(f"{status}:{signature}".encode()).hexdigest()
                rejected_dispatches[index] = (resolved, f"dispatch-rejected:{digest}")
                normalized_calls[index] = ToolCall(call.id, CALL_TOOL, {}, call.arguments_status)
            else:
                normalized_calls[index] = resolved
        truncated_batch = bool(normalized_calls) and result.finish_reason in _OUTPUT_LIMIT_REASONS
        tool_batch_exceeds_budget = bool(normalized_calls) and (
            tool_budget_exhausted or (
                tool_call_limit is not None and len(normalized_calls) > max(0, tool_call_limit - tool_calls_used)
            )
        )
        rejected_batch_code = (
            "agent.repeatedToolCall" if normalized_calls and tool_repair_finalization
            else "agent.toolCallLimitReached" if tool_batch_exceeds_budget
            else "agent.outputLimitReached" if truncated_batch else None
        )
        tool_calls_used += len(normalized_calls)
        if noninteractive and rejected_batch_code:
            run._noninteractive_incomplete = True
        output_budget = result.provider_data.get("output_budget", {})
        if not isinstance(output_budget, dict):
            output_budget = {}
        first_signals = [
            value for value in provider_timing.values() if isinstance(value, int)
        ]
        performance = {
            **({'cacheComparison': result.cache_diagnostic} if get_runtime_config().cache_eval_ledger else {}),
            **({"replayedThinkingBlocks": replayed} if (replayed := result.cache_diagnostic.get("replayedThinkingBlocks")) is not None else {}),
            "modelRequest": model_requests,
            "toolCallsUsed": tool_calls_used,
            "researchToolCallsUsed": research_tool_calls_used,
            "maxToolCalls": tool_call_limit,
            "effectiveToolCount": effective_tool_count,
            "offeredToolCount": len(schemas),
            "offeredToolNames": [schema["name"] for schema in schemas],
            "toolSchemaTokens": tool_schema_tokens,
            "modelId": model.model_id,
            "providerId": str(provider.id),
            "estimatedInputTokens": projection.estimated_input_tokens,
            "inputTokenSource": projection.input_token_source,
            "inputBudgetTokens": projection.input_budget_tokens,
            "reservedOutputTokens": projection.reserved_output_tokens,
            "safetyReserveTokens": runtime_settings.safety_reserve_tokens,
            **{
                key: output_budget[key]
                for key in (
                    "estimatedInputTokens", "finalEstimatedInputTokens", "guardedInputTokens",
                    "reservedOutputTokens", "allocatedOutputTokens", "transmittedMaxOutputTokens",
                    "safetyReserveTokens", "manualLimit", "providerLimit", "helperLimit",
                    "mode", "estimationPolicy", "mediaInputTokensUnknown",
                )
                if key in output_budget
            },
            "contextPreparationMs": max(
                0, round((provider_started_at - context_started_at) * 1_000)
            ),
            "contextPreparation": {**context_timings, **projection.preparation},
            "providerDurationMs": provider_duration_ms,
            "timeToFirstSignalMs": min(first_signals) if first_signals else None,
            "durableMemoryReferences": injected_memory_count,
            "priorSessionEpisodes": injected_episode_count,
            **provider_timing,
        }
        performance["breakdown"] = context_breakdown(
            projection.messages, performance["estimatedInputTokens"], tool_schema_tokens, model.characters_per_token,
        )
        if diagnostics_active:
            schedule_diagnostic_event(
                chat_session.user_id, "model.timing", component="provider",
                session_id=chat_session.id, run_id=run.id, correlation_id=model_correlation_id,
                payload={
                    "modelRequest": model_requests,
                    "contextPreparationMs": performance["contextPreparationMs"],
                    "contextPreparation": performance["contextPreparation"],
                    "providerDurationMs": provider_duration_ms,
                    "timeToFirstSignalMs": performance["timeToFirstSignalMs"],
                    "toolToModelMs": tool_to_model_ms,
                    **provider_timing,
                },
            )
            schedule_diagnostic_event(
                chat_session.user_id,
                "model.completed",
                component="provider",
                session_id=chat_session.id,
                run_id=run.id,
                correlation_id=model_correlation_id,
                payload={
                    "finishReason": result.finish_reason,
                    "usage": result.usage,
                    "cache": result.cache_diagnostic,
                    "toolCalls": [
                        {"id": call.id, "name": call.name, **(
                            {"argumentsStatus": call.arguments_status} if call.arguments_status is not None else {}
                        )} for call in normalized_calls
                    ],
                    "performance": performance,
                },
            )
        # Keep completed-generation evidence across rollback, without provider replay data.
        visible_response.generation_diagnostics = {
            "_matoloop": {"performance": performance},
            "usage": {
                key: value for key, value in result.usage.items()
                if key in {
                    "input_tokens", "output_tokens", "total_tokens", "reasoning_tokens",
                    "cached_input_tokens", "cache_write_input_tokens",
                } and type(value) is int and value >= 0
            },
            **({"finish_reason": result.finish_reason} if result.finish_reason in {
                "stop", "tool_calls", "content_filter", *_OUTPUT_LIMIT_REASONS,
            } else {}),
        }
        if memory_write_pending and not rejected_batch_code and (
            not normalized_calls
            or any(
                call.name not in offered_tool_names
                for call in normalized_calls
            )
        ):
            memory_write_retries += 1
            if memory_write_retries > REQUIRED_MEMORY_WRITE_RETRIES:
                raise AgentRunError("agent.requiredMemoryWriteMissing")
            continue
        if openscad_source_review_pending is not None and not rejected_batch_code:
            review_root, review_path = openscad_source_review_pending
            review_call = normalized_calls[0] if len(normalized_calls) == 1 else None
            if (
                review_call is None or not (
                    review_call.name == "read" and review_call.arguments.get("root") == review_root
                    and review_call.arguments.get("path") == review_path
                )
            ):
                openscad_source_review_retries += 1
                if (
                    openscad_source_review_retries
                    > REQUIRED_OPENSCAD_SOURCE_REVIEW_RETRIES
                ):
                    raise AgentRunError(
                        "agent.requiredOpenScadSourceReviewMissing"
                    )
                continue
        serialized_calls = [
            {
                "id": call.id,
                "name": call.name,
                "arguments": agent_run_support._safe_tool_arguments(call.name, call.arguments),
                "toolDisplay": tool_display(
                    call.name,
                    agent_run_support._safe_tool_arguments(call.name, call.arguments),
                    selected.tools[call.name].definition
                    if (selected := dispatch_toolset if call.via_dispatch else effective_toolset) is not None
                    and call.name in selected.tools
                    else None,
                ),
            }
            for call in normalized_calls
        ] or None
        if not normalized_calls and result.finish_reason in _OUTPUT_LIMIT_REASONS:
            raise AgentRunError("agent.outputLimitReached")
        assistant_content = canonical_assistant_content(result.content)
        if not assistant_content.strip() and visible_response.content.strip():
            assistant_content = canonical_assistant_content(visible_response.content)
        if not normalized_calls and not tool_repair_finalization and (
            openscad_render_pending
            or (
                not live_voice and "render_openscad" in turn_tools.available_names
                and _OPENSCAD_FENCE_PATTERN.search(assistant_content)
            )
        ):
            openscad_render_pending = True
            openscad_render_retries += 1
            if openscad_render_retries > REQUIRED_OPENSCAD_RENDER_RETRIES:
                raise AgentRunError("agent.requiredOpenScadRenderMissing")
            continue
        if not normalized_calls and not assistant_content.strip():
            fallback = can_disable_reasoning and ai_settings.reasoning_effort != ReasoningEffort.NONE
            if tool_execution_stopped or empty_response_retries >= EMPTY_RESPONSE_RETRIES + int(fallback):
                raise AgentRunError("agent.emptyResponse")
            empty_response_retries += 1
            await discard_model_response(retry_hint=_EMPTY_RESPONSE_REPAIR_HINT)
            logger.warning("Agent run %s received an empty model response; retrying", run.id)
            continue
        empty_response_retries = 0
        simulated_tool_call = not normalized_calls and agent_run_support._has_simulated_tool_call(assistant_content)
        if simulated_tool_call and not tool_execution_stopped:
            if simulated_tool_call_repair_used or not offered_tool_names:
                await discard_model_response()
                raise AgentRunError("agent.simulatedToolCall")
            simulated_tool_call_repair_used = True
            await discard_model_response(retry_hint=_SIMULATED_TOOL_CALL_REPAIR_HINT)
            continue
        rejected_final_response = tool_execution_stopped and simulated_tool_call
        privacy_repair_used = False
        if privacy_repair_notice_pending:
            visible_response.warnings.append(_PRIVACY_TOOL_REPAIR_NOTICE)
            privacy_repair_notice_pending = False
        assistant, continued = await persist_model_response(
            cls, db, run, chat_session, visible_response,
            model_selection=model_selection,
            chat_usage_sample=provider_turn_state.chat_usage.snapshot() if provider_turn_state.chat_usage else None,
            result=result,
            calls=normalized_calls,
            serialized_calls=serialized_calls,
            content=assistant_content,
            trust_level=model_trust_level,
            memory_write_pending=memory_write_pending,
            openscad_render_pending=openscad_render_pending,
            openscad_source_review_pending=openscad_source_review_pending,
            rejected_batch_code=rejected_batch_code,
            rejected_final_response=rejected_final_response,
            completion_cause=(
                "agent.repeatedToolCall" if tool_repair_finalization else
                "agent.toolCallLimitReached" if tool_budget_exhausted else None
            ),
            performance=performance,
            memory_overview_runtime_state=memory_overview_runtime_state,
            streamed_reasoning_state=streamed_reasoning_state,
            research_used=research_used,
            research_sources=research_sources,
            research_source_titles=research_source_titles,
            hold_response=hold_response,
        )
        if continued:
            continuation_context_stale = True
            continue
        if rejected_final_response:
            raise AgentRunError("agent.repeatedToolCall" if tool_repair_finalization else "agent.toolCallLimitReached")
        if not normalized_calls:
            if has_children(run.id):
                await agent_run_support._publish_run_phase(
                    run.id, "processing_tool", tool="task", activityLabel="Subagenten arbeiten",
                )
                if tool_execution_stopped:
                    await stop_children_waiting_for_instruction(cls, run.id)
                await wait_for_children(cls, run.id)
                continue
            await agent_run_support._publish_run_phase(run.id, "finalizing")
            return

        # ponytail: finish the issued batch before a redirected stop; explicit stops stay immediate.
        cls._tool_active_runs.add(run.id)
        try:
            batch = await execute_tool_batch(
                cls, db, run, chat_session, assistant, normalized_calls, serialized_calls,
                toolset=effective_toolset, offered_names=offered_tool_names,
                dispatch_toolset=dispatch_toolset,
                rejected_dispatches=rejected_dispatches,
                discoverable_dispatch_names=turn_tools.discoverable_dispatch_names,
                delegation_tool_names=turn_tools.available_names, live_voice=live_voice,
                media_question=(media_user.content or "")[:8_000] if media_user else None,
                root_files=root_files, memory_state=memory_state,
                model=model, provider=provider, ai_settings=ai_settings,
                runtime_settings=runtime_settings, tool_settings=tool_settings,
                limits=instance_limits, integration_settings=integration_settings,
                identity=agent_identity, agent_profile_id=agent_profile_id,
                skill_state=skill_state, execution_client=execution_client,
                records=records, projection=projection,
                trust_level=model_trust_level,
                excluded_memory_content_hashes=excluded_memory_content_hashes,
                delegated=delegated, max_tool_calls=tool_call_limit,
                tool_calls_used=tool_calls_used,
                execution_binding={
                    "executionAgentId": str(execution_client.agent_id) if execution_client else None,
                    "executionAgentAlias": selected_execution_agent.display_name if selected_execution_agent else None,
                },
                rejected_batch_code=rejected_batch_code,
                truncated_batch=truncated_batch,
                tool_batch_exceeds_budget=tool_batch_exceeds_budget,
                failed_tool_call_signatures=failed_tool_call_signatures,
                failed_tool_call_details=failed_tool_call_details,
                repeat_notice_rounds=repeat_notice_rounds,
                retried_transient_reads=retried_transient_reads,
                successful_research_calls=successful_research_calls,
                research_sources=research_sources, research_source_titles=research_source_titles,
                openscad_pending_paths=openscad_pending_paths,
                session_read_cursors=session_read_cursors,
                one_time_secrets=one_time_secrets,
                run_secret_refs=run_secret_refs,
                model_request=model_request, diagnostics_active=diagnostics_active,
                next_helper_request=next_helper_request,
                count_helper_request=count_helper_request,
                attachment_service=AttachmentService,
                research_tool_calls_used=research_tool_calls_used, research_used=research_used,
                openscad_render_pending=openscad_render_pending,
                openscad_render_retries=openscad_render_retries,
                openscad_source_review_pending=openscad_source_review_pending,
                openscad_source_review_retries=openscad_source_review_retries,
                repository_entries=repository_entries,
                repository_authorize_block=repository_authorize_block,
                repository_read_cache=repository_read_cache,
                pending_tool_repairs=pending_tool_repairs,
            )
        finally:
            cls._tool_active_runs.discard(run.id)
        last_tool_result_at = batch.last_result_persisted_at
        if run.id in cls._redirected_runs and run.id in cls._user_cancelled_runs:
            raise asyncio.CancelledError
        if batch.end_turn:
            if await cls._await_continuations(run.id):
                await cls._resume_continuation(db, run, visible_response)
                continuation_context_stale = True
                continue
            cls._cancellable_runs.discard(run.id)
            await agent_run_support._publish_run_phase(run.id, "finalizing")
            return
        research_tool_calls_used = batch.research_tool_calls_used
        research_used = batch.research_used
        openscad_render_pending = batch.openscad_render_pending
        openscad_render_retries = batch.openscad_render_retries
        openscad_source_review_pending = batch.openscad_source_review_pending
        openscad_source_review_retries = batch.openscad_source_review_retries
        repeated_tool_call_limit_reached = batch.repeated_tool_call_limit_reached
        memory_workflow_started = batch.memory_workflow_started
        memory_workflow_resolved = batch.memory_workflow_resolved
        memory_write_attempted = batch.memory_write_attempted
        resolved_memory_outcome = batch.resolved_memory_outcome
        if tool_repair_finalization:
            raise AgentRunError("agent.repeatedToolCall")
        if tool_budget_exhausted:
            raise AgentRunError("agent.toolCallLimitReached")
        if tool_batch_exceeds_budget:
            budget_finalization = True
            continue
        budget_finalization = tool_call_limit is not None and tool_calls_used >= tool_call_limit
        if truncated_batch:
            truncated_tool_batches += 1
            if not budget_finalization and truncated_tool_batches > TRUNCATED_TOOL_BATCH_RETRIES:
                raise AgentRunError("agent.outputLimitReached")
            continue
        if memory_workflow_resolved:
            memory_write_pending = False
            memory_write_retries = 0
            memory_write_outcome = resolved_memory_outcome
        elif memory_write_pending or memory_workflow_started:
            consume_retry = memory_write_pending or memory_write_attempted
            memory_write_pending = True
            memory_write_outcome = None
            if consume_retry:
                memory_write_retries += 1
            if memory_write_retries > REQUIRED_MEMORY_WRITE_RETRIES and not budget_finalization:
                raise AgentRunError("agent.requiredMemoryWriteMissing")
        if repeated_tool_call_limit_reached and not budget_finalization:
            if memory_write_pending or openscad_render_pending or openscad_source_review_pending:
                raise AgentRunError("agent.repeatedToolCall")
            # Keep the offer stable; the harness rejects any further calls before execution.
            tool_repair_finalization = True

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.context import ContextHistory
from mato_loop_backend.agent.media_model_helpers import media_model_handlers
from mato_loop_backend.agent.noninteractive import noninteractive_policy
from mato_loop_backend.agent.openscad_preview import verify_preview
from mato_loop_backend.agent.projection import (
    ContextProjection,
    _tool_result_reference,
    tool_result_recipe,
)
from mato_loop_backend.agent.repository_instructions import (
    RepositoryAuthorizationBlock,
    RepositoryReadCache,
    check_repository_instruction_targets,
    is_repository_rule_path,
)
from mato_loop_backend.agent.research import _add_research_sources
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_support import (
    _RESEARCH_TOOL_NAMES,
    MEMORY_WRITE_OUTCOME_PRIORITY,
)
from mato_loop_backend.agent.session_settings import apply_run_session_settings
from mato_loop_backend.agent.subagents import run_task
from mato_loop_backend.agent.tool_repairs import repairable_tool_error, tool_repair_key
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.error_contract import error_payload
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import ExecutionClient
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.group_access import group_access
from mato_loop_backend.media.attachments import AttachmentError, AttachmentService
from mato_loop_backend.memory import policy as memory_policy
from mato_loop_backend.models import AgentRun, ChatSession, Message, WebSearchPolicy
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionRequest
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.sessions.state import is_session_deleted
from mato_loop_backend.settings import (
    AgentRuntimeSettings,
    AiSettings,
    InstanceLimits,
    IntegrationSettings,
    MemorySettings,
    SettingsStore,
    ToolSettings,
    load_effective_ai,
)
from mato_loop_backend.settings.models import (
    EffectiveAgentIdentity,
    LlmProviderConfig,
    ModelConfig,
    TrustLevel,
    effective_model_trust,
)
from mato_loop_backend.skills import RunSkillState
from mato_loop_backend.tools.context import ResultSource, ToolContext
from mato_loop_backend.tools.contracts import (
    PERMISSION_REASON_ARGUMENT,
    RepositoryInstructionsChanged,
    ToolAttachment,
    ToolCallSuperseded,
    ToolDefinition,
    ToolFileAction,
    ToolResult,
)
from mato_loop_backend.tools.discovery import CALL_TOOL, DISPATCH_TOOL
from mato_loop_backend.tools.registry import EffectiveToolSet
from mato_loop_backend.tools.secrets import effective_sudo_reference


def _diagnostic_tool_error(
    content: str, metadata: dict[str, Any], definition: ToolDefinition | None,
) -> dict[str, Any]:
    code = metadata.get("errorCode")
    validation = metadata.get("argumentsRejected") is True and code == "tool.invalidArguments"
    if validation:
        phase = "validation"
    elif code in {"tool.cursorInvalid", "file.omittedContent"}:
        phase = "tool"
    else:
        return {}
    details = {"errorPhase": phase}
    try:
        descriptor = json.loads(content)["error"]
    except (ValueError, KeyError, TypeError):
        return details
    if not isinstance(descriptor, dict):
        return details
    params = descriptor.get("params")
    params = params if isinstance(params, dict) else {}
    field = descriptor.get("field")
    if isinstance(field, str):
        # Keep only known top-level schema names, never arbitrary keys or nested paths.
        root_field = field.split(".", 1)[0].split("[", 1)[0]
        properties = definition.schema()["parameters"].get("properties", {}) if definition else {}
        if root_field in properties or (validation and root_field == PERMISSION_REASON_ARGUMENT):
            details["errorField"] = root_field
    if validation and params.get("reason") in (
        "missing", "extra_field", "invalid_type", "invalid_value", "invalid_choice", "invalid_uuid",
        "invalid_format", "invalid_json", "too_short", "too_long", "too_large", "below_minimum", "above_maximum",
    ):
        details["errorReason"] = params["reason"]
    return details


async def persist_tool_result(
    db: AsyncSession,
    run: AgentRun,
    session: ChatSession,
    call: ToolCall,
    *,
    content: str,
    metadata: dict[str, Any],
    attachments: tuple[ToolAttachment, ...],
    file_actions: tuple[ToolFileAction, ...],
    trust_level: TrustLevel,
    limits: InstanceLimits,
    attachment_service: type[AttachmentService],
    execution_binding: dict[str, Any] | None = None,
) -> tuple[Message, str, dict[str, Any]]:
    tool_message = Message(
        session_id=session.id,
        role="tool",
        content=(json.dumps({**json.loads(content), "content": ""}, ensure_ascii=False)
                 if call.name == "session_tool_result_read" and metadata.get("guardedSkillPage") else content),
        tool_call_id=call.id,
        trust_level=trust_level.value,
        provider_data={
            "_matoloop": {
                "runId": str(run.id),
                "toolName": call.name,
                **tool_result_recipe(call.name, metadata, run),
                **({"outputPreview": False} if metadata.get("outputPreview") is False else {}),
                **(execution_binding or {}),
                **({"shellExecution": metadata["shellExecution"]}
                   if call.name == "shell_run" and isinstance(metadata.get("shellExecution"), dict) else {}),
                **({"userEditedArguments": True} if metadata.get("userEdited") is True else {}),
                **({"errorCode": metadata["errorCode"]} if isinstance(metadata.get("errorCode"), str) else {}),
                **({"noMatches": True} if metadata.get("noMatches") or metadata.get("resultCount") == 0 else {}),
                **({"partial": True} if metadata.get("partial") else {}),
                **({"argumentsRejected": True} if metadata.get("argumentsRejected") is True else {}),
                **({"repositoryInstructionsDeferred": True} if metadata.get("repositoryInstructionsDeferred") is True else {}),
                **({"toolRepair": metadata["toolRepair"]} if "toolRepair" in metadata else {}),
                **({"skillLoad": metadata["skillLoad"]} if call.name == "load_skill"
                   and not metadata.get("errorCode") and isinstance(metadata.get("skillLoad"), dict) else {}),
                **({"skillReferenceRead": metadata["skillReferenceRead"]} if call.name in {"read", "read_skill_file"}
                   and not metadata.get("errorCode") and isinstance(metadata.get("skillReferenceRead"), dict) else {}),
                **({"toolDiscovery": metadata["toolDiscovery"]}
                   if call.name == "search_tools" and not metadata.get("errorCode")
                   and isinstance(metadata.get("toolDiscovery"), dict) else {}),
                **({"computerRead": metadata["computerRead"]} if isinstance(metadata.get("computerRead"), dict) else {}),
                **({key: metadata[key] for key in ("readKind", "mediaModel", "processingMode")
                    if isinstance(metadata.get(key), str)} if call.name == "read" else {}),
                **({"repositoryInstructionTargets": metadata["repositoryInstructionTargets"]}
                   if isinstance(metadata.get("repositoryInstructionTargets"), dict) else {}),
                **({"preparedReply": metadata["preparedReply"]} if isinstance(metadata.get("preparedReply"), dict) else {}),
                **({"suppressResponseNotification": True}
                   if call.name in {"notify", "silence"}
                   and metadata.get("suppressResponseNotification") is True
                   and not metadata.get("errorCode") else {}),
                "fileOutputsPending": True,
                "fileActions": [
                    {
                        "operation": action.operation,
                        "root": action.root,
                        **({"rootIdentity": action.root_identity} if action.root in {"session", "vfs"} else {}),
                        "path": action.path,
                        "filename": action.filename,
                        "sizeBytes": action.size_bytes,
                        "kind": action.kind,
                        **({"sourcePath": action.source_path, "sourceRoot": action.source_root}
                           if action.source_path is not None else {}),
                        **({"paths": list(action.paths)} if action.paths is not None else {}),
                        **({"archiveRootContents": True} if action.archive_root_contents else {}),
                        **({"presentation": action.presentation} if action.presentation != "result" else {}),
                        **({"fileId": action.file_id, "fileRevision": action.file_revision}
                           if action.file_id is not None else {}),
                        **({
                            "executionAgentId": action.execution_agent_id,
                            "currentDirectory": action.current_directory,
                        } if action.root == "workspace" else {}),
                    }
                    for action in file_actions
                ],
            }
        },
    )
    db.add(tool_message)
    attachments_committed = False
    try:
        await db.flush()
        service = attachment_service(settings=limits, run_id=run.id)
        for position, attachment in enumerate(attachments):
            if (
                attachment.file_root_id is not None
                and attachment.file_id is not None
                and attachment.file_path is not None
            ):
                await service.create_reference(
                    db, tool_message,
                    file_root_id=attachment.file_root_id,
                    file_id=attachment.file_id,
                    file_revision=attachment.file_revision,
                    file_path=attachment.file_path,
                    filename=attachment.filename,
                    position=position,
                    category=attachment.category,
                    mime_type=attachment.mime_type,
                    metadata={
                        **attachment.metadata,
                        "toolOutputPresentation": attachment.presentation,
                    },
                )
            else:
                await service.create_attachment(
                    db, tool_message, attachment.data, attachment.mime_type,
                    kind=attachment.kind,
                    filename=attachment.filename,
                    position=position,
                    metadata={
                        **attachment.metadata,
                        "toolOutputPresentation": attachment.presentation,
                    },
                    category=attachment.category,
                    purpose="artifact",
                    source_file_root_id=attachment.file_root_id,
                    file_id=attachment.file_id,
                    processed_document=attachment.processed_document,
                )
        commit_task = asyncio.create_task(db.commit())
        try:
            await asyncio.shield(commit_task)
        except asyncio.CancelledError:
            while not commit_task.done():
                try:
                    await asyncio.shield(commit_task)
                except asyncio.CancelledError:
                    continue
            await commit_task
            attachments_committed = True
            raise
        attachments_committed = True
        if metadata.get("executionAgentChanged") is True:
            await run_events.publish(run.id, {
                "type": "session.executionAgentChanged",
                "executionAgentId": str(run.execution_agent_id),
            })
    except AttachmentError as exc:
        await db.rollback()
        content = json.dumps(
            error_payload(exc.code, fallback_code="tool.executionFailed"),
            ensure_ascii=False,
        )
        metadata = {"errorCode": exc.code}
        tool_message = Message(
            session_id=session.id, role="tool", content=content,
            tool_call_id=call.id, trust_level=trust_level.value,
            provider_data={"_matoloop": {
                "runId": str(run.id), "toolName": call.name,
                **(execution_binding or {}),
                "errorCode": exc.code, "fileOutputsPending": True,
            }},
        )
        db.add(tool_message)
        await db.commit()
    except BaseException:
        if not attachments_committed:
            await db.rollback()
        raise
    return tool_message, content, metadata


@dataclass
class ToolBatchResult:
    last_result_persisted_at: float | None = None
    end_turn: bool = False
    research_tool_calls_used: int = 0
    research_used: bool = False
    openscad_render_pending: bool = False
    openscad_render_retries: int = 0
    openscad_source_review_pending: tuple[str, str] | None = None
    openscad_source_review_retries: int = 0
    repeated_tool_call_limit_reached: bool = False
    user_denied_batch: bool = False
    memory_workflow_started: bool = False
    memory_workflow_resolved: bool = False
    memory_write_attempted: bool = False
    resolved_memory_outcome: str | None = None


async def execute_tool_batch(
    runtime,
    db: AsyncSession,
    run: AgentRun,
    session: ChatSession,
    assistant: Message,
    calls: list[ToolCall],
    serialized_calls: list[dict[str, Any]],
    *,
    toolset: EffectiveToolSet | None,
    offered_names: set[str],
    rejected_dispatches: dict[int, tuple[ToolResult, str]],
    dispatch_toolset: EffectiveToolSet | None = None,
    discoverable_dispatch_names: set[str] | frozenset[str] = frozenset(),
    root_files: RootFileService,
    memory_state: memory_policy.EffectiveMemory,
    virtual_id: str | None = None,
    model: ModelConfig,
    provider: LlmProviderConfig,
    ai_settings: AiSettings,
    runtime_settings: AgentRuntimeSettings,
    tool_settings: ToolSettings,
    limits: InstanceLimits,
    integration_settings: IntegrationSettings,
    identity: EffectiveAgentIdentity,
    agent_profile_id: UUID | None,
    skill_state: RunSkillState,
    execution_client: ExecutionClient | None,
    history: ContextHistory,
    projection: ContextProjection,
    trust_level: TrustLevel,
    excluded_memory_content_hashes: frozenset[str],
    delegated: bool,
    max_tool_calls: int | None,
    tool_calls_used: int,
    execution_binding: dict[str, Any],
    rejected_batch_code: str | None,
    truncated_batch: bool,
    tool_batch_exceeds_budget: bool,
    failed_tool_call_signatures: dict[str, str],
    failed_tool_call_details: dict[str, tuple[str, str | None, str | None]],
    repeat_notice_rounds: dict[str, int],
    retried_transient_reads: set[str],
    successful_research_calls: dict[str, dict[str, Any]],
    research_sources: dict[str, str],
    research_source_titles: dict[str, str],
    openscad_pending_paths: set[tuple[str, str]],
    session_read_cursors: dict[UUID, UUID | None],
    result_sources: dict[UUID, ResultSource],
    one_time_secrets: dict[UUID, str],
    run_secret_refs: dict[str, str],
    model_request: int,
    diagnostics_active: bool,
    next_helper_request,
    count_helper_request,
    attachment_service: type[AttachmentService],
    research_tool_calls_used: int,
    research_used: bool,
    openscad_render_pending: bool,
    openscad_render_retries: int,
    openscad_source_review_pending: tuple[str, str] | None,
    openscad_source_review_retries: int,
    repository_entries: dict[str, dict] | None = None,
    delegation_tool_names: frozenset[str] | None = None,
    media_question: str | None = None,
    repository_authorize_block: RepositoryAuthorizationBlock | None = None,
    repository_read_cache: RepositoryReadCache | None = None,
    pending_tool_repairs: dict[str, Message] | None = None,
) -> ToolBatchResult:
    noninteractive = noninteractive_policy(run)
    if pending_tool_repairs is None:
        pending_tool_repairs = {}

    def clear_failure(signature: str) -> None:
        failed_tool_call_signatures.pop(signature, None)
        failed_tool_call_details.pop(signature, None)
        repeat_notice_rounds.pop(signature, None)

    state = ToolBatchResult(
        research_tool_calls_used=research_tool_calls_used,
        research_used=research_used,
        openscad_render_pending=openscad_render_pending,
        openscad_render_retries=openscad_render_retries,
        openscad_source_review_pending=openscad_source_review_pending,
        openscad_source_review_retries=openscad_source_review_retries,
    )
    superseded = False
    repository_deferred = False
    deferred_content = json.dumps({
        "executed": False,
        "repositoryInstructionsUpdated": True,
        "message": "This call and the remaining batch were not executed. Review the repository instructions in the next context and call again if still appropriate.",
    })
    invalid_question_batch = any(call.name in {"question", "secret_input"} for call in calls) and len(calls) != 1
    invalid_skill_batch = any(call.name == "load_skill" for call in calls) and len(calls) != 1
    invalid_agent_batch = any(call.name == "select_execution_agent" for call in calls) and len(calls) != 1
    exclusive_error_code = (
        "question.exclusiveCallRequired" if invalid_question_batch else
        "skill.loadMustBeExclusive" if invalid_skill_batch else
        "agent.endTurnMustBeExclusive" if len(calls) != 1 and any(call.name == "end_turn" for call in calls) else
        "executionAgent.exclusiveCallRequired" if invalid_agent_batch else None
    )

    async def current_tool_memory() -> memory_policy.EffectiveMemory:
        if delegated or not (await group_access(db, session.user_id)).memory:
            return memory_policy.EffectiveMemory(False, False, False)
        current_settings = await SettingsStore.load(db, MemorySettings, user_id=session.user_id)
        current_ai = await load_effective_ai(db, session.user_id)
        from mato_loop_backend.agent.adaptive import virtual_target

        current_model = virtual_target(current_ai, virtual_id, run_support._model_for_id(current_ai, model.id))
        current_provider = run_support._provider_for_model(current_ai, current_model) if current_model else None
        if (current_provider is None or current_model is None or current_provider.id != provider.id
                or effective_model_trust(current_provider, current_model) != trust_level):
            return memory_policy.EffectiveMemory(False, False, False)
        return memory_policy.effective_memory(session, current_settings, current_provider, current_model)

    async def ask(
        context: ToolContext,
        authorize: Callable[..., Awaitable[PermissionDecision]],
        request: PermissionRequest,
        *, check_only: bool = False,
    ) -> PermissionDecision:
        decision = await authorize(
            request, check_only=check_only,
            **({"bound_integration_id": context.bound_options.get("integration_id")}
               if noninteractive else {}),
        )
        if (request.capability in {"memory.read", "memory.write"}
                and (decision == PermissionDecision.ALLOW or check_only and decision == PermissionDecision.ASK)):
            # The authorization may have waited while Memory or the bound model changed.
            memory = await current_tool_memory()
            if not (memory.tools_enabled and (memory.read_enabled if request.capability == "memory.read"
                                              else memory.write_enabled)):
                return PermissionDecision.DENY
        if (decision not in {PermissionDecision.DENY, PermissionDecision.USER_DENIED}
                and repository_entries is not None and repository_authorize_block is not None
                and execution_client is not None):
            targets, changed = await check_repository_instruction_targets(
                request, execution_client, history.owned(), checked_entries=repository_entries,
                authorize_block=repository_authorize_block,
                target_paths=context.repository_target_paths,
                discovery_scope=(session.user_id, session.id),
                before_remote_io=db.commit,
                read_cache=repository_read_cache,
            )
            if targets is not None:
                context.repository_target_paths = tuple(targets["paths"])
            if changed:
                raise RepositoryInstructionsChanged(targets)
        if not check_only and decision == PermissionDecision.ALLOW and execution_client is not None:
            await runtime._start_git_tracking(db, run, request)
        return decision

    active_reads: set[asyncio.Task[ToolResult]] = set()

    async def execute_one(
        index: int, call: ToolCall, *, parallel: bool,
    ) -> AsyncGenerator[asyncio.Task[ToolResult], None]:
        nonlocal superseded, repository_deferred
        read_started = False
        started_at = None
        execution_ms = None
        user_denied = False
        selected_toolset = dispatch_toolset if call.via_dispatch else toolset
        bound_tool = selected_toolset.tools.get(call.name) if selected_toolset is not None else None
        tool_label = bound_tool.definition.label if bound_tool else None
        display = serialized_calls[index]["toolDisplay"]
        await run_support._publish_run_phase(
            run.id, "processing_tool", tool=call.name, toolLabel=tool_label,
            toolDisplay=display, toolCallId=call.id, index=index, total=len(calls),
        )
        await db.refresh(session)
        apply_run_session_settings(session, run)
        attachments = ()
        file_actions = ()
        memory_available_now = True
        memory_write_available_now = True
        current_memory_state = memory_state
        authentication_scope = ""
        if call.name == "shell_run" and call.arguments.get("elevated") is True and execution_client is not None:
            reference = await effective_sudo_reference(
                db, session, run_secret_refs, execution_client.agent_id, call.arguments.get("sudo_password_ref"),
            )
            authentication_scope = f":agent={execution_client.agent_id}:sudo={reference}"
        call_signature = run_support._tool_call_signature(call)
        call_signature += authentication_scope
        validation_signature = "arguments:" + run_support._tool_call_signature(call, include_reason=True)
        rejected_dispatch = rejected_dispatches.get(index)
        if rejected_dispatch is not None:
            dispatch_error, call_signature = rejected_dispatch
            validation_signature = "arguments:" + call_signature
        unoffered_direct = not call.via_dispatch and call.name not in offered_names
        if unoffered_direct:
            # A rejected direct call must not block the same action via a valid route.
            call_signature = "not-offered-directly:" + call_signature
            validation_signature = "not-offered-directly:" + validation_signature
        if (call.arguments.get("root") in {"workspace", "computer"}
                or call.name in {"shell_run", "apply_patch"}
                or call.name in {"edit_file", "write_file"} and "root" not in call.arguments):
            call_signature += f":directory={run.current_directory_snapshot}"
            validation_signature += f":directory={run.current_directory_snapshot}"
        is_research_call = (
            session.web_search_policy != WebSearchPolicy.DISABLED
            and call.name in _RESEARCH_TOOL_NAMES
        )
        repeated_research_call = is_research_call and call_signature in successful_research_calls
        failure_signature = validation_signature if validation_signature in failed_tool_call_signatures else call_signature
        if call.name in {"memory_write", "memory_retrieve", "memory_browse", "context_search"}:
            current_memory_state = await current_tool_memory()
            memory_available_now = current_memory_state.tools_enabled and current_memory_state.read_enabled
            memory_write_available_now = current_memory_state.tools_enabled and current_memory_state.write_enabled
        if exclusive_error_code is not None:
            content = json.dumps(error_payload(exclusive_error_code), ensure_ascii=False)
            metadata = {"errorCode": exclusive_error_code}
        if not rejected_batch_code and not repository_deferred and is_research_call and not repeated_research_call and not state.user_denied_batch:
            state.research_tool_calls_used += 1
        tool_trust = trust_level
        if superseded:
            content = json.dumps(error_payload("tool.superseded"), ensure_ascii=False)
            metadata = {"errorCode": "tool.superseded"}
        elif rejected_batch_code is not None:
            params = None
            metadata = {"errorCode": rejected_batch_code}
            if truncated_batch and not tool_batch_exceeds_budget:
                params = {"reason": "truncated_batch", "executed": False, "hint": (
                    "No calls in this output-truncated batch were executed. Return the complete batch "
                    "again with full schema-valid arguments; keep the response concise."
                )}
                metadata["toolRepair"] = "pending"
            content = json.dumps(error_payload(rejected_batch_code, params=params), ensure_ascii=False)
        elif state.repeated_tool_call_limit_reached:
            content = json.dumps(error_payload("agent.repeatedToolCall"), ensure_ascii=False)
            metadata = {"errorCode": "agent.repeatedToolCall"}
        elif exclusive_error_code is not None:
            pass
        elif repository_deferred:
            content = deferred_content
            metadata = {"repositoryInstructionsDeferred": True}
        elif state.user_denied_batch:
            content = json.dumps(error_payload("tool.skippedAfterUserDenial"), ensure_ascii=False)
            metadata = {"errorCode": "tool.skippedAfterUserDenial"}
        elif call.name == "secret_input" and max_tool_calls is not None and tool_calls_used >= max_tool_calls:
            content = json.dumps(error_payload("agent.toolCallLimitReached"), ensure_ascii=False)
            metadata = {"errorCode": "agent.toolCallLimitReached"}
        elif repeated_research_call:
            if repeat_notice_rounds.setdefault("research:" + call_signature, model_request) != model_request:
                state.repeated_tool_call_limit_reached = True
            previous_metadata = successful_research_calls[call_signature]
            content = json.dumps({
                "alreadyCompleted": True,
                "message": "This exact research call already succeeded. Use the existing evidence and finalize the answer.",
                "toolResultReference": previous_metadata["toolResultReference"],
            }, ensure_ascii=False)
            metadata = {
                "alreadyCompleted": True, "sources": previous_metadata.get("sources", []),
            }
        elif (
            failure_signature in failed_tool_call_signatures
        ) and not run_support._retryable_transient_read(
            call, call_signature, failed_tool_call_signatures, retried_transient_reads,
        ):
            first_notice = repeat_notice_rounds.setdefault(failure_signature, model_request) == model_request
            prior_error = failed_tool_call_signatures[failure_signature]
            if not first_notice:
                state.repeated_tool_call_limit_reached = True
            hint = (
                "This call did not run. Correct the previous error or use a different approach."
                if first_notice else
                "Tool execution stopped. Report what was completed and what remains without calling tools."
            )
            if first_notice and prior_error == "file.omittedContent":
                hint = "This call did not run. Reread the affected files and build fresh arguments from their current contents."
            previous_id, field, reason = failed_tool_call_details[failure_signature]
            previous_code = prior_error.split(":", 1)[0]
            content = json.dumps(error_payload(
                "agent.repeatedToolCall", field=field,
                params={"hint": hint, "previousErrorCode": previous_code, **({"reason": reason} if reason else {})},
            ), ensure_ascii=False)
            metadata = {
                "errorCode": "agent.repeatedToolCall",
                "repeatOf": {"toolCallId": previous_id, "errorCode": previous_code},
            }
            if first_notice:
                metadata["toolRepair"] = "pending"
            if first_notice and prior_error == "tool.invalidArguments:notStarted":
                metadata["argumentsRejected"] = True
        elif rejected_dispatch is not None:
            content, metadata = dispatch_error.content, dispatch_error.metadata
        elif (
            bound_tool is None
            or (not call.via_dispatch and call.name not in offered_names)
            or (noninteractive is not None and not noninteractive.allows_call(call))
            or (not memory_available_now and call.name != "context_search")
            or (call.name == "memory_write" and not memory_write_available_now)
        ):
            params = {"executed": False}
            if call.name == "memory_write" and not memory_write_available_now:
                params["reason"] = "memory_write_unavailable"
            elif not memory_available_now and call.name != "context_search":
                params["reason"] = "memory_read_unavailable"
            elif unoffered_direct and CALL_TOOL in offered_names and call.name in discoverable_dispatch_names:
                params["reason"] = "use_dispatch"
                params["hint"] = (
                    f'This tool was not executed. Call {CALL_TOOL} with name "{call.name}" '
                    "and arguments matching its schema. Use search_tools if you need the parameters."
                    if dispatch_toolset is not None and call.name in dispatch_toolset.tools else
                    f'This tool was not executed. Use search_tools with query "{call.name}", '
                    f'then use {CALL_TOOL} with the returned name and schema.'
                )
            content = json.dumps(error_payload("tool.unavailable", params=params), ensure_ascii=False)
            metadata = {"errorCode": "tool.unavailable"}
        else:
            if call_signature in failed_tool_call_signatures:
                retried_transient_reads.add(call_signature)
            approval_resolution: dict[str, str] = {}
            authorize = partial(
                runtime._authorize, db, run, session, call,
                root_files=root_files, approval_resolution=approval_resolution,
            )

            question = partial(runtime._request_question, db, run, session, call)
            tool_context = ToolContext(
                db=db, run_id=run.id, session=session, tool_call=call,
                root_files=root_files, integration_settings=integration_settings,
                ask_handler=authorize, question_handler=question, tool_settings=tool_settings,
                assistant_message_id=assistant.id,
                memory_read_enabled=current_memory_state.read_enabled and current_memory_state.tools_enabled,
                memory_write_enabled=current_memory_state.write_enabled,
                memory_trust_level=trust_level,
                excluded_memory_content_hashes=excluded_memory_content_hashes,
                model_id=model.id, model_trust_level=trust_level,
                agent_persona_id=identity.persona.id, agent_profile_id=agent_profile_id,
                skill_state=skill_state,
                check_permission=partial(runtime._authorize, db, run, session, root_files=root_files, check_only=True),
                reuse_skill_history=not delegated and session.session_type == "chat" and not run.automation_origin,
                shell_background_allowed=(
                    not delegated and not run.automation_origin
                    and session.session_type == "chat" and session.parent_session_id is None
                ),
                approval_resolution=approval_resolution, execution_client=execution_client,
                result_sources=result_sources,
                session_read_cursors=session_read_cursors, one_time_secrets=one_time_secrets,
                run_secret_refs=run_secret_refs,
                task_handler=(
                    partial(
                        run_task, runtime, db, run, session, tool_call_id=call.id,
                        tool_settings=tool_settings, tool_names=delegation_tool_names if delegation_tool_names is not None else offered_names,
                        integration_settings=integration_settings, max_tool_calls=max_tool_calls,
                    ) if not delegated else None
                ),
                arguments_edited_handler=partial(
                    run_support._persist_edited_tool_arguments,
                    db, run.id, assistant, serialized_calls,
                    index, call, bound_tool.definition if bound_tool else None,
                ),
            )
            if call.name in {"read", "webfetch", "render_openscad"}:
                tool_context.media, analyze_image_batch = media_model_handlers(
                    db=db, run=run, session=session, ai_settings=ai_settings,
                    model=model, provider=provider,
                    runtime_settings=runtime_settings, tool_settings=tool_settings, question=media_question,
                    tool_phase={"tool": call.name, "toolLabel": tool_label, "toolDisplay": display,
                                "toolCallId": call.id, "index": index, "total": len(calls)},
                    next_model_request=next_helper_request, count_model_request=count_helper_request,
                )
                tool_context.media.document_budget = max(0, projection.input_budget_tokens - projection.estimated_input_tokens)
            tool_context.ask_handler = partial(ask, tool_context, authorize)
            assert selected_toolset is not None
            if await is_session_deleted(db, session):
                raise AgentRunError("session.inTrash")
            started_at = time.monotonic()
            if diagnostics_active:
                schedule_diagnostic_event(
                    session.user_id, "tool.started", component="tool",
                    session_id=session.id, run_id=run.id, correlation_id=call.id,
                    payload={
                        "name": call.name, "display": display,
                        "modelRequest": model_request,
                        "argumentKeys": sorted(call.arguments),
                        "executionAgentId": str(run.execution_agent_id) if run.execution_agent_id else None,
                    },
                )
            async def execute_bound_tool() -> ToolResult:
                try:
                    if noninteractive:
                        noninteractive.on_phase(call.name)
                        try:
                            async with asyncio.timeout(8):
                                output = await selected_toolset.execute(call, tool_context)
                        except TimeoutError:
                            return ToolResult.error("provider.timeout")
                        if output.attachments or output.file_actions or (
                            output.trust_level == TrustLevel.PRIVATE and trust_level == TrustLevel.PUBLIC
                        ):
                            return ToolResult.error("permission.denied")
                        if len(output.content) > 6000:
                            run._noninteractive_incomplete = True
                            output.content = output.content[:6000] + "\n[Tool output truncated]"
                        return output
                    if call.name == "task" and execution_client is not None:
                        await runtime._start_git_tracking(db, run, None)
                    return await selected_toolset.execute(call, tool_context)
                finally:
                    nonlocal execution_ms
                    if diagnostics_active:
                        execution_ms = round((time.monotonic() - started_at) * 1_000)

            try:
                if parallel:
                    handler_started = asyncio.get_running_loop().create_future()
                    tool_context.handler_started = lambda: handler_started.set_result(None)
                    task = asyncio.create_task(execute_bound_tool())
                    read_started = True
                    active_reads.add(task)
                    # Only the opted-in handler may overlap. Registry preparation and
                    # authorization still own the shared database session exclusively.
                    await asyncio.wait(
                        (handler_started, task), return_when=asyncio.FIRST_COMPLETED,
                    )
                    yield task
                    tool_result = await task
                    active_reads.discard(task)
                else:
                    tool_result = await execute_bound_tool()
            except ToolCallSuperseded:
                superseded = True
                tool_result = ToolResult.error("tool.superseded")
            except RepositoryInstructionsChanged as exc:
                repository_deferred = True
                tool_result = ToolResult(deferred_content, {
                    "repositoryInstructionsDeferred": True,
                    "repositoryInstructionTargets": exc.targets,
                })
            except Exception as exc:
                if diagnostics_active:
                    schedule_diagnostic_event(
                        session.user_id, "tool.failed", component="tool",
                        session_id=session.id, run_id=run.id, correlation_id=call.id,
                        payload={
                            "name": call.name, "exceptionClass": type(exc).__name__,
                            "durationMs": round((time.monotonic() - started_at) * 1_000),
                        },
                    )
                raise
            if (repository_read_cache is not None and not tool_result.metadata.get("repositoryInstructionsDeferred")
                    and tool_context.repository_target_paths
                    and (call.name in {"create_directory", "copy_path", "delete_path", "move_path"}
                         or call.name in {"apply_patch", "edit_file", "write_file", "shell_run"}
                         and any(map(is_repository_rule_path, tool_context.repository_target_paths)))):
                repository_read_cache.clear()
            if (repository_entries is not None and execution_client is not None
                    and tool_context.repository_target_paths
                    and not isinstance(tool_result.metadata.get("errorCode"), str)):
                tool_result.metadata["repositoryInstructionTargets"] = {
                    "executionAgentId": str(execution_client.agent_id),
                    "currentDirectory": execution_client.current_directory,
                    "paths": list(tool_context.repository_target_paths),
                }
            if authentication_scope and reference is None:
                reference = await effective_sudo_reference(
                    db, session, run_secret_refs, execution_client.agent_id, call.arguments.get("sudo_password_ref"),
                )
                authentication_scope = f":agent={execution_client.agent_id}:sudo={reference}"
            if tool_result.metadata.get("userEdited") is True or authentication_scope:
                call_signature = run_support._tool_call_signature(call)
                call_signature += authentication_scope
                if (call.arguments.get("root") in {"workspace", "computer"}
                        or call.name in {"shell_run", "apply_patch"}
                        or call.name in {"edit_file", "write_file"} and "root" not in call.arguments):
                    call_signature += f":directory={run.current_directory_snapshot}"
            if tool_context.user_denied:
                if tool_result.metadata.get("errorCode") != "permission.userDenied":
                    tool_result = ToolResult.error("permission.userDenied")
                state.user_denied_batch = True
                user_denied = True
            content = tool_result.content
            metadata = tool_result.metadata
            if metadata.get("errorCode") == "permission.denied" and "denial_reason" in approval_resolution:
                payload = json.loads(content)
                payload["error"].setdefault("params", {})["reason"] = approval_resolution["denial_reason"]
                content = json.dumps(payload, ensure_ascii=False)
            if metadata.get("privateIntegrationData") is True and session.parent_session_id is not None:
                session.private_integration_data_used = True
            attachments = tool_result.attachments
            file_actions = tool_result.file_actions
            tool_trust = (
                TrustLevel.PRIVATE if trust_level == TrustLevel.PRIVATE
                or tool_result.trust_level == TrustLevel.PRIVATE else TrustLevel.PUBLIC
            )
            if (call.name == "render_openscad" and call.arguments.get("output", "preview") == "preview"
                    and not isinstance(metadata.get("errorCode"), str)):
                content = await verify_preview(
                    content, attachments, run=run, session=session,
                    records=history.visible, projected_messages=projection.messages,
                    analyze_image_batch=analyze_image_batch,
                )
                # Preview bytes are consumed by inline verification, not session artifacts.
                attachments = ()
                file_actions = ()
        if parallel and not read_started:
            await finish_reads()
        workflow_repair = (
            call.name == "memory_write"
            or (call.name == "render_openscad" and state.openscad_render_pending)
        )
        repair_key = call_signature if rejected_dispatch is not None else tool_repair_key(call, run)
        repairable = repairable_tool_error(call, metadata, workflow=workflow_repair)
        error_code = metadata.get("errorCode")
        previous_repairs = []
        if repair_key is not None and not metadata.get("repositoryInstructionsDeferred") and (
            repairable or (not error_code and not metadata.get("alreadyCompleted"))
            or error_code == "agent.repeatedToolCall"
        ):
            if previous := pending_tool_repairs.pop(repair_key, None):
                previous_repairs.append(previous)
            if call.name == "apply_patch" and not error_code:
                # Omitted patch arguments have no target to match; recover on a fresh
                # successful patch in the same workspace, without changing replay guards.
                key = tool_repair_key(call, run, without_patch_paths=True)
                if previous := pending_tool_repairs.pop(key, None):
                    previous_repairs.append(previous)
        if repairable:
            metadata["toolRepair"] = "pending"
        if noninteractive and metadata.get("errorCode"):
            run._noninteractive_incomplete = True
        duration_ms = round((time.monotonic() - started_at) * 1_000) if diagnostics_active and started_at is not None else None
        persistence_started_at = time.monotonic() if diagnostics_active else None
        tool_message, content, metadata = await persist_tool_result(
            db, run, session, call, content=content, metadata=metadata,
            attachments=attachments, file_actions=file_actions,
            trust_level=tool_trust,
            limits=limits, attachment_service=attachment_service,
            execution_binding=execution_binding,
        )
        error_details = _diagnostic_tool_error(content, metadata, (
            DISPATCH_TOOL if call.name == CALL_TOOL else bound_tool.definition if bound_tool else None
        ))
        if persistence_started_at is not None:
            state.last_result_persisted_at = time.monotonic()
            # The ordinal survives dispatch and disambiguates repeated call IDs across rounds.
            disposition = (
                "rejected" if rejected_dispatch or metadata.get("argumentsRejected") else
                "user-edited" if metadata.get("userEdited") is True else
                "sanitized" if serialized_calls[index]["arguments"] != call.arguments else "unchanged"
            )
            schedule_diagnostic_event(
                session.user_id, "tool.completed", component="tool",
                session_id=session.id, run_id=run.id, correlation_id=call.id,
                payload={
                    "name": call.name, "errorCode": metadata.get("errorCode"),
                    "messageId": str(tool_message.id), "resultCharacters": len(content),
                    "attachmentCount": len(attachments), "durationMs": duration_ms, "userDenied": user_denied,
                    "functionCallIndex": index + 1, "argumentDisposition": disposition,
                    "modelRequest": model_request,
                    "dispatchMs": execution_ms,
                    "persistenceMs": round((state.last_result_persisted_at - persistence_started_at) * 1_000),
                    **({"repeatOf": metadata["repeatOf"]} if "repeatOf" in metadata else {}),
                    **({"argumentsStatus": call.arguments_status}
                       if metadata.get("errorCode") and call.arguments_status is not None else {}),
                    **error_details,
                },
            )
        for previous_repair in previous_repairs:
            previous_repair.provider_data = {
                **previous_repair.provider_data,
                "_matoloop": {
                    **previous_repair.provider_data["_matoloop"],
                    "toolRepair": "superseded" if metadata.get("errorCode") else "recovered",
                },
            }
            await db.commit()
            await run_events.publish(run.id, {
                "type": "message.updated", "messageId": str(previous_repair.id),
            })
        error_code = metadata.get("errorCode")
        if repairable and repair_key is not None:
            pending_tool_repairs[repair_key] = tool_message
        await run_events.publish(run.id, {
            "type": "tool.completed", "tool": call.name, "toolLabel": tool_label,
            "messageId": str(tool_message.id),
            **({"createdAt": tool_message.created_at.isoformat()}
               if call.name == "end_turn" and tool_message.created_at is not None else {}),
            "toolDisplay": display, "toolCallId": call.id,
            "output": content[:500], "metadata": metadata,
        })
        if error_code == "tool.superseded":
            return
        if metadata.get("repositoryInstructionsDeferred") is True:
            return
        if not isinstance(error_code, str):
            if call.name == "end_turn" and not call.via_dispatch:
                state.end_turn = True
            elif call.name == "render_openscad" and call.arguments.get("output", "preview") == "preview":
                rendered_root = call.arguments.get("root")
                rendered_path = call.arguments.get("path")
                project_path = call.arguments.get("projectPath")
                was_pending = state.openscad_render_pending
                if isinstance(rendered_root, str) and isinstance(rendered_path, str) and openscad_pending_paths:
                    covered_paths = {
                        item for item in openscad_pending_paths
                        if item[0] == rendered_root and (
                            item[1] == rendered_path or (
                                isinstance(project_path, str) and (
                                    project_path == "." or item[1] == project_path
                                    or item[1].startswith(project_path.rstrip("/") + "/")
                                )
                            )
                        )
                    }
                    openscad_pending_paths.difference_update(covered_paths)
                    state.openscad_render_pending = bool(openscad_pending_paths)
                else:
                    state.openscad_render_pending = False
                if not state.openscad_render_pending:
                    state.openscad_render_retries = 0
                    if was_pending and isinstance(rendered_root, str) and isinstance(rendered_path, str):
                        state.openscad_source_review_pending = (rendered_root, rendered_path)
                        state.openscad_source_review_retries = 0
            elif (call.name in {"write_file", "edit_file"}
                  and isinstance(call.arguments.get("path"), str)
                  and call.arguments["path"].casefold().endswith(".scad")):
                state.openscad_render_pending = True
                root = call.arguments.get("root", "computer")
                path = call.arguments.get("path")
                if isinstance(root, str) and isinstance(path, str):
                    openscad_pending_paths.add((root, path))
                state.openscad_source_review_pending = None
            elif call.name == "read" and state.openscad_source_review_pending == (
                call.arguments.get("root"), call.arguments.get("path"),
            ):
                state.openscad_source_review_pending = None
                state.openscad_source_review_retries = 0
        if (call.name == "memory_retrieve" and metadata.get("memoryWritePending") is True
                and not isinstance(error_code, str)):
            state.memory_workflow_started = True
        if call.name == "memory_write":
            state.memory_workflow_started = True
            state.memory_write_attempted = True
            outcome: str | None = None
            if error_code in {"permission.denied", "permission.userDenied"}:
                state.memory_workflow_resolved = True
                outcome = "denied"
            elif error_code == "tool.skippedAfterUserDenial":
                state.memory_workflow_resolved = True
            elif not isinstance(error_code, str):
                state.memory_workflow_resolved = True
                reported = metadata.get("memoryWriteOutcome")
                outcome = reported if reported in {"stored", "forgotten", "duplicate"} else "stored"
            if outcome is not None and (
                state.resolved_memory_outcome is None
                or MEMORY_WRITE_OUTCOME_PRIORITY[outcome]
                > MEMORY_WRITE_OUTCOME_PRIORITY[state.resolved_memory_outcome]
            ):
                state.resolved_memory_outcome = outcome
        if rejected_batch_code or error_code == "agent.repeatedToolCall" or metadata.get("alreadyCompleted"):
            pass
        elif error_code in {
            "question.exclusiveCallRequired", "skill.loadMustBeExclusive",
            "executionAgent.exclusiveCallRequired", "agent.endTurnMustBeExclusive",
        }:
            clear_failure(call_signature)
            retried_transient_reads.discard(call_signature)
        elif isinstance(error_code, str):
            # Validation repairs may change metadata; execution retries must change the action.
            failure_signature = validation_signature if error_code == "tool.invalidArguments" else call_signature
            repeat_notice_rounds.pop(failure_signature, None)
            failed_tool_call_details[failure_signature] = (call.id, error_details.get("errorField"), error_details.get("errorReason"))
            failed_tool_call_signatures[failure_signature] = (
                "tool.invalidArguments:notStarted" if metadata.get("argumentsRejected") is True else
                "approval.targetChanged:notStarted" if metadata.get("retryAfterFreshApproval") is True else error_code
            )
        else:
            if bound_tool is not None and any(action.mutates for action in bound_tool.definition.actions):
                # A successful mutation changes preconditions, not omitted historical input.
                for signature in [
                    key for key, reason in failed_tool_call_signatures.items()
                    if reason != "file.omittedContent"
                ]:
                    clear_failure(signature)
                retried_transient_reads.clear()
            else:
                clear_failure(call_signature)
                clear_failure(validation_signature)
                retried_transient_reads.discard(call_signature)
            if call.name in _RESEARCH_TOOL_NAMES:
                state.research_used = True
                _add_research_sources(research_sources, metadata, research_source_titles)
                successful_research_calls[call_signature] = {
                    **metadata,
                    "toolResultReference": _tool_result_reference(tool_message.id, tool_message.content),
                }
        if call.name == "todo_write" and not isinstance(error_code, str):
            await run_events.publish(run.id, {
                "type": "todo.updated", "todos": json.loads(content)["todos"],
            })
        if error_code == "executionAgent.unavailable":
            raise AgentRunError(error_code)
        updated_identity = metadata.get("agentIdentity")
        if isinstance(updated_identity, dict):
            await run_events.publish(run.id, {
                "type": "agent.identity.updated", "identity": updated_identity,
            })

    pending: list[AsyncGenerator[asyncio.Task[ToolResult], None]] = []
    pending_signatures: set[str] = set()

    async def finish_reads() -> None:
        while pending:
            execution = pending.pop(0)
            try:
                await anext(execution, None)
            finally:
                await execution.aclose()
        pending_signatures.clear()

    try:
        for index, call in enumerate(calls):
            selected_toolset = dispatch_toolset if call.via_dispatch else toolset
            bound = selected_toolset.tools.get(call.name) if selected_toolset is not None else None
            parallel = bool(
                bound is not None
                and bound.definition.parallel_read
                and bound.definition.actions
                and all(
                    action.category in {"read", "read_sensitive"} and not action.mutates
                    for action in bound.definition.actions
                )
            )
            signature = run_support._tool_call_signature(call)
            if not parallel or len(pending) >= 4 or signature in pending_signatures:
                await finish_reads()
            execution = execute_one(index, call, parallel=parallel)
            task = await anext(execution, None)
            if task is not None:
                pending.append(execution)
                pending_signatures.add(signature)
                if task.done():
                    # Apply preparation failures and user denials before admitting more calls.
                    await finish_reads()
        await finish_reads()
    finally:
        for task in active_reads:
            task.cancel()
        await asyncio.gather(*active_reads, return_exceptions=True)
        for execution in pending:
            await execution.aclose()
    return state

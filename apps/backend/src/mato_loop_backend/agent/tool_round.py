from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.media_model_helpers import media_model_handlers
from mato_loop_backend.agent.openscad_preview import verify_preview
from mato_loop_backend.agent.projection import ContextProjection, _tool_result_reference
from mato_loop_backend.agent.repository_instructions import (
    check_repository_instruction_targets,
)
from mato_loop_backend.agent.research import _add_research_sources
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_support import (
    _RESEARCH_TOOL_NAMES,
    MEMORY_WRITE_OUTCOME_PRIORITY,
)
from mato_loop_backend.agent.script_round import (
    ScriptChildResult,
    ScriptRound,
    finish_script_result,
)
from mato_loop_backend.agent.script_tools import SCRIPT_TOOL
from mato_loop_backend.agent.session_settings import apply_run_session_settings
from mato_loop_backend.agent.subagents import run_tasks
from mato_loop_backend.agent.tool_repairs import repairable_tool_error, tool_repair_key
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.error_contract import error_payload
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import ExecutionClient
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.media.attachments import AttachmentError, AttachmentService
from mato_loop_backend.memory import policy as memory_policy
from mato_loop_backend.models import AgentRun, ChatSession, Message, WebSearchPolicy
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionRequest
from mato_loop_backend.providers.base import (
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_IMAGES,
    ProviderImageInput,
    ToolCall,
)
from mato_loop_backend.sessions.state import is_session_deleted
from mato_loop_backend.settings import (
    AgentRuntimeSettings,
    AiSettings,
    InstanceLimits,
    IntegrationSettings,
    MemorySettings,
    SettingsStore,
    ToolSettings,
)
from mato_loop_backend.settings.models import (
    EffectiveAgentIdentity,
    LlmProviderConfig,
    ModelConfig,
    TrustLevel,
)
from mato_loop_backend.skills import RunSkillState
from mato_loop_backend.tools.arguments import EditFileArguments
from mato_loop_backend.tools.context import ToolContext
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
from mato_loop_backend.tools.display import tool_display
from mato_loop_backend.tools.registry import EffectiveToolSet
from mato_loop_backend.tools.secrets import effective_sudo_reference


def _diagnostic_tool_error(
    content: str, metadata: dict[str, Any], definition: ToolDefinition | None,
) -> dict[str, Any]:
    code = metadata.get("errorCode")
    validation = metadata.get("argumentsRejected") is True and code == "tool.invalidArguments"
    if code == "tool.scriptStepFailed":
        return {"errorPhase": "script_step"}
    if code == "tool.scriptJavaScriptFailed":
        phase = "script"
    elif validation:
        phase = "validation"
    elif code == "tool.cursorInvalid":
        phase = "tool"
    elif code in ("tool.scriptFailed", "tool.scriptNoProgress", "tool.scriptOutputLimit", "tool.scriptTimedOut"):
        return {"errorPhase": "script"}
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
    if code == "tool.scriptJavaScriptFailed" and params.get("stage") in ("compilation", "execution", "evaluation"):
        details["scriptStage"] = params["stage"]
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
    ephemeral_output: bool,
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
                **({"outputPreview": False} if metadata.get("outputPreview") is False else {}),
                **(execution_binding or {}),
                **({"shellExecution": metadata["shellExecution"]}
                   if call.name == "shell_run" and isinstance(metadata.get("shellExecution"), dict) else {}),
                **({"userEditedArguments": True} if metadata.get("userEdited") is True else {}),
                **({"errorCode": metadata["errorCode"]} if isinstance(metadata.get("errorCode"), str) else {}),
                **({"argumentsRejected": True} if metadata.get("argumentsRejected") is True else {}),
                **({"repositoryInstructionsDeferred": True} if metadata.get("repositoryInstructionsDeferred") is True else {}),
                **({"toolRepair": metadata["toolRepair"]} if "toolRepair" in metadata else {}),
                **({"toolSnapshot": metadata["toolSnapshot"]} if isinstance(metadata.get("toolSnapshot"), dict) else {}),
                **({"skillLoad": metadata["skillLoad"]} if call.name == "load_skill"
                   and not metadata.get("errorCode") and isinstance(metadata.get("skillLoad"), dict) else {}),
                **({"skillReferenceRead": metadata["skillReferenceRead"]} if call.name == "read"
                   and not metadata.get("errorCode") and isinstance(metadata.get("skillReferenceRead"), dict) else {}),
                **({"toolDiscovery": metadata["toolDiscovery"]}
                   if call.name == "search_tools" and not metadata.get("errorCode")
                   and isinstance(metadata.get("toolDiscovery"), dict) else {}),
                **({"computerRead": metadata["computerRead"]} if isinstance(metadata.get("computerRead"), dict) else {}),
                **({"liveHistoryProjection": metadata["liveHistoryProjection"]}
                   if call.name in {"session_read", "session_tool_result_read"}
                   and isinstance(metadata.get("liveHistoryProjection"), dict) else {}),
                **({"repositoryInstructionTargets": metadata["repositoryInstructionTargets"]}
                   if isinstance(metadata.get("repositoryInstructionTargets"), dict) else {}),
                **({"preparedReply": metadata["preparedReply"]} if isinstance(metadata.get("preparedReply"), dict) else {}),
                **({"suppressResponseNotification": True}
                   if call.name in {"notify", "silence"}
                   and metadata.get("suppressResponseNotification") is True
                   and not metadata.get("errorCode") else {}),
                "fileOutputsPending": not ephemeral_output or bool(attachments or file_actions),
                "fileActions": [
                    {
                        "operation": action.operation,
                        "root": action.root,
                        **({"rootIdentity": action.root_identity} if action.root == "session" else {}),
                        "path": action.path,
                        "filename": action.filename,
                        "sizeBytes": action.size_bytes,
                        "kind": action.kind,
                        **({"sourcePath": action.source_path, "sourceRoot": action.source_root}
                           if action.source_path is not None else {}),
                        **({"paths": list(action.paths)} if action.paths is not None else {}),
                        **({"archiveRootContents": True} if action.archive_root_contents else {}),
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


def session_edit_replay_key(name: str, arguments: dict[str, Any], root_files: RootFileService) -> str | None:
    """Identify the same plain session edit within a live turn, not across runs."""
    if name != "edit_file" or arguments.get("root") not in ("files", "session"):
        return None
    value = {key: item for key, item in arguments.items() if key != "_reason"}
    value["root"] = "session"
    try:
        edit = EditFileArguments.model_validate(value)
        path = root_files.normalize_relative_path(edit.path)
    except (ValidationError, RootFileError):
        return None
    if edit.elevated or edit.old_text is None or edit.new_text is None:
        return None
    effect = json.dumps([path, edit.old_text, edit.new_text, edit.replace_all], ensure_ascii=True)
    return hashlib.sha256(effect.encode()).hexdigest()


def script_mutation_key(
    call: ToolCall, definition: ToolDefinition | None, run: AgentRun, root_files: RootFileService,
) -> tuple[str, str] | None:
    if key := session_edit_replay_key(call.name, call.arguments, root_files):
        return key, "tool.scriptEditAlreadyApplied"
    if definition is None or not any(
        action.mutates or action.category in {"write", "delete"} for action in definition.actions
    ):
        return None
    # Exact replay protection, not an assertion that different arguments have different effects.
    signature = run_support._tool_call_signature(call)
    arguments = call.arguments
    # Only workspace-backed calls can resolve the same arguments differently after a directory change.
    workspace = (
        definition.required_operation in {"shell.run", "filesystem.patch"}
        or any(arguments.get(field) in ("workspace", "computer") for field in (
            "root", "source_root", "destination_root",
        ))
        or (call.name in {"edit_file", "write_file"} and "root" not in arguments)
        or (call.name == "edit_image" and any(
            isinstance(image, dict) and image.get("root") in ("workspace", "computer")
            for image in (arguments.get("images") if isinstance(arguments.get("images"), list) else [])
        ))
    )
    agent_id = str(run.execution_agent_id) if workspace or definition.tool_type == "computer" else None
    directory = run.current_directory_snapshot if workspace else None
    effect = json.dumps([agent_id, directory, signature])
    return hashlib.sha256(effect.encode()).hexdigest(), "tool.scriptActionAlreadyApplied"


@dataclass
class ToolBatchResult:
    script_tool_calls_used: int = 0
    read_evidence_available: bool = False
    script_no_progress: bool = False
    recorded_tool_calls: int = 0
    made_tool_progress: bool = False
    research_tool_calls_used: int = 0
    research_used: bool = False
    openscad_render_pending: bool = False
    openscad_render_retries: int = 0
    openscad_source_review_pending: tuple[str, str] | None = None
    openscad_source_review_retries: int = 0
    repeated_tool_call_seen: bool = False
    repeated_tool_call_limit_reached: bool = False
    omitted_patch_repeat_limit_reached: bool = False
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
    script_names: frozenset[str] = frozenset(),
    restore_script_arguments: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    root_files: RootFileService,
    memory_state: memory_policy.EffectiveMemory,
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
    records: list[Message],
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
    repeated_tool_call_repair_available: bool,
    failed_tool_call_signatures: dict[str, str],
    retried_transient_reads: set[str],
    successful_research_calls: dict[str, dict[str, Any]],
    research_sources: dict[str, str],
    research_source_titles: dict[str, str],
    openscad_pending_paths: set[tuple[str, str]],
    session_read_cursors: dict[UUID, UUID | None],
    one_time_secrets: dict[UUID, str],
    run_secret_refs: dict[str, str],
    ephemeral_images: dict[tuple[UUID, int, str, int], ProviderImageInput],
    live_tool_calls: dict[UUID, list[dict[str, Any]]],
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
    repository_authorize: Callable[[PermissionRequest], Awaitable[PermissionDecision]] | None = None,
    pending_tool_repairs: dict[str, Message] | None = None,
    recorded_tool_calls: int = 0,
    interrupted_script_actions: dict[tuple[str, str], UUID] | None = None,
) -> ToolBatchResult:
    if pending_tool_repairs is None:
        pending_tool_repairs = {}
    if interrupted_script_actions is None:
        interrupted_script_actions = {}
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
        "executionAgent.exclusiveCallRequired" if invalid_agent_batch else None
    )

    async def ask(
        context: ToolContext,
        authorize: Callable[..., Awaitable[PermissionDecision]],
        request: PermissionRequest,
        *, check_only: bool = False,
    ) -> PermissionDecision:
        decision = await authorize(request, check_only=check_only)
        if (decision not in {PermissionDecision.DENY, PermissionDecision.USER_DENIED}
                and repository_entries is not None and repository_authorize is not None
                and execution_client is not None):
            targets, changed = await check_repository_instruction_targets(
                request, execution_client, records, repository_authorize, repository_entries,
                target_paths=context.repository_target_paths,
                discovery_scope=(session.user_id, session.id),
                before_remote_io=db.commit,
            )
            if targets is not None:
                context.repository_target_paths = tuple(targets["paths"])
            if changed:
                raise RepositoryInstructionsChanged(targets)
        return decision

    active_reads: set[asyncio.Task[ToolResult]] = set()

    def bound_set(call: ToolCall, *, script_child: bool = False) -> EffectiveToolSet | None:
        if call.via_dispatch:
            return dispatch_toolset
        if not script_child or dispatch_toolset is None or call.name not in dispatch_toolset.tools:
            return toolset
        direct = toolset.tools.get(call.name) if toolset else None
        routed = dispatch_toolset.tools[call.name]
        instance = routed.definition.instance_argument
        if direct is None or (instance and any(
            key == call.arguments.get(instance) for key, _ in routed.integration_revisions
        )):
            return dispatch_toolset
        return toolset

    async def execute_one(
        index: int, call: ToolCall, *, parallel: bool, script_parent: str | None = None,
        child_result: list[tuple[Message, str, dict[str, Any]]] | None = None,
    ) -> AsyncGenerator[asyncio.Task[ToolResult], None]:
        nonlocal superseded, repository_deferred
        script: ScriptRound | None = None
        read_started = False
        started_at = None
        user_denied = False
        selected_toolset = bound_set(call, script_child=script_parent is not None)
        bound_tool = selected_toolset.tools.get(call.name) if selected_toolset is not None else None
        tool_label = bound_tool.definition.label if bound_tool else None
        async def record_script_call(arguments):
            safe = run_support._safe_tool_arguments(call.name, arguments)
            item = {"id": call.id, "name": call.name, "arguments": safe,
                    "toolDisplay": tool_display(call.name, safe, bound_tool.definition if bound_tool else None),
                    "scriptParent": script_parent}
            provider_data = dict(assistant.provider_data or {})
            host = dict(provider_data.get("_matoloop", {}))
            entries = dict(host.get("scriptToolCalls", {}))
            item["scriptIndex"] = entries.get(call.id, {}).get("scriptIndex", len(entries))
            entries[call.id] = item
            assistant.provider_data = {**provider_data, "_matoloop": {**host, "scriptToolCalls": entries}}
            await db.commit()
            await run_events.publish(run.id, {"type": "message.updated", "messageId": str(assistant.id)})
            return item["toolDisplay"]

        display = (await record_script_call(call.arguments) if script_parent is not None
                   else serialized_calls[index]["toolDisplay"])
        await run_support._publish_run_phase(
            run.id, "processing_tool", tool=call.name, toolLabel=tool_label,
            toolDisplay=display, toolCallId=call.id, index=index, total=len(calls),
        )
        await db.refresh(session)
        apply_run_session_settings(session, run)
        attachments = ()
        file_actions = ()
        ephemeral_output = False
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
        rejected_dispatch = rejected_dispatches.get(index) if script_parent is None else None
        if rejected_dispatch is not None:
            dispatch_error, call_signature = rejected_dispatch
            validation_signature = "arguments:" + call_signature
        unoffered_direct = not call.via_dispatch and script_parent is None and call.name not in offered_names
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
        if call.name in {"memory_write", "memory_retrieve", "memory_browse", "context_search"}:
            current_settings = await SettingsStore.load(db, MemorySettings, user_id=session.user_id)
            current_memory_state = memory_policy.effective_memory(
                session, current_settings, provider, model,
            )
            if delegated:
                current_memory_state = memory_policy.EffectiveMemory(False, False, False)
            memory_available_now = current_memory_state.read_enabled
            memory_write_available_now = current_memory_state.write_enabled
        if exclusive_error_code is not None:
            content = json.dumps(error_payload(exclusive_error_code), ensure_ascii=False)
            metadata = {"errorCode": exclusive_error_code}
        if not rejected_batch_code and not repository_deferred and is_research_call and not repeated_research_call and not state.user_denied_batch:
            state.research_tool_calls_used += 1
        tool_trust = trust_level
        mutation_key = (
            script_mutation_key(call, bound_tool.definition if bound_tool else None, run, root_files)
            if interrupted_script_actions else None
        )
        applied_action = interrupted_script_actions.get(mutation_key) if mutation_key is not None else None
        if superseded:
            content = json.dumps(error_payload("tool.superseded"), ensure_ascii=False)
            metadata = {"errorCode": "tool.superseded"}
        elif rejected_batch_code is not None:
            rejected = error_payload(rejected_batch_code)
            if truncated_batch and not tool_batch_exceeds_budget:
                rejected["repair"] = (
                    "No calls in this output-truncated batch were executed. Return the complete batch "
                    "again with full schema-valid arguments; keep the response concise."
                )
            content = json.dumps(rejected, ensure_ascii=False)
            metadata = {"errorCode": rejected_batch_code}
            if truncated_batch and not tool_batch_exceeds_budget:
                metadata["toolRepair"] = "pending"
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
            state.repeated_tool_call_seen = True
            if not repeated_tool_call_repair_available:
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
            call_signature in failed_tool_call_signatures
            or validation_signature in failed_tool_call_signatures
        ) and not run_support._retryable_transient_read(
            call, call_signature, failed_tool_call_signatures, retried_transient_reads,
        ):
            state.repeated_tool_call_seen = True
            omitted_patch_retry = (
                call.name == "apply_patch" and failed_tool_call_signatures.get(call_signature) == "file.omittedContent"
            )
            if not repeated_tool_call_repair_available:
                state.repeated_tool_call_limit_reached = True
                state.omitted_patch_repeat_limit_reached = omitted_patch_retry
            hint = None
            if omitted_patch_retry:
                hint = (
                    "Tool execution stopped. Report what was completed and what remains without calling tools."
                    if state.omitted_patch_repeat_limit_reached
                    else "Read the affected files and construct a new patch. Do not copy historical patch arguments."
                )
            content = json.dumps(error_payload(
                "agent.repeatedToolCall", params={"hint": hint} if hint else None,
            ), ensure_ascii=False)
            metadata = {"errorCode": "agent.repeatedToolCall"}
            if omitted_patch_retry:
                metadata["omittedPatchRetry"] = True
            if repeated_tool_call_repair_available:
                metadata["toolRepair"] = "pending"
            if (repeated_tool_call_repair_available
                    and failed_tool_call_signatures.get(validation_signature) == "tool.invalidArguments:notStarted"):
                metadata["argumentsRejected"] = True
        elif rejected_dispatch is not None:
            content, metadata = dispatch_error.content, dispatch_error.metadata
        elif (
            bound_tool is None
            or (not call.via_dispatch and call.name not in (offered_names if script_parent is None else script_names))
            or (not memory_available_now and call.name != "context_search")
            or (call.name == "memory_write" and not memory_write_available_now)
        ):
            unavailable = error_payload("tool.unavailable")
            if unoffered_direct and CALL_TOOL in offered_names and call.name in discoverable_dispatch_names:
                repair = (
                    f'This tool was not executed. Call {CALL_TOOL} with name "{call.name}" '
                    "and arguments matching its discovered schema."
                    if dispatch_toolset is not None and call.name in dispatch_toolset.tools else
                    f'This tool was not executed. Use search_tools with query "{call.name}", '
                    f'then use {CALL_TOOL} with the returned name and schema.'
                )
                content = json.dumps({**unavailable, "repair": repair}, ensure_ascii=False)
            else:
                content = json.dumps(unavailable, ensure_ascii=False)
            metadata = {"errorCode": "tool.unavailable"}
        elif applied_action is not None and mutation_key is not None:
            result = ToolResult.error(mutation_key[1], params={"messageId": str(applied_action)})
            content, metadata = result.content, result.metadata
        else:
            if call_signature in failed_tool_call_signatures:
                retried_transient_reads.add(call_signature)
            approval_resolution: dict[str, str] = {}
            authorize = partial(
                runtime._authorize, db, run, session, call,
                root_files=root_files, approval_resolution=approval_resolution,
            )

            question = partial(runtime._request_question, db, run, session, call)
            tool_phase = {
                "tool": call.name, "toolLabel": tool_label, "toolDisplay": display,
                "toolCallId": call.id, "index": index, "total": len(calls),
            }
            (
                pdf_vision_handler, video_analysis_handler, video_target,
                analyze_image_batch, fallback_vision_model,
                audio_analysis_handler, audio_target,
            ) = media_model_handlers(
                db=db, run=run, session=session, ai_settings=ai_settings,
                model=model, model_trust_level=trust_level,
                runtime_settings=runtime_settings, tool_settings=tool_settings,
                tool_phase=tool_phase,
                next_model_request=next_helper_request,
                count_model_request=count_helper_request,
            )
            tool_context = ToolContext(
                db=db, run_id=run.id, session=session, tool_call=call,
                root_files=root_files, integration_settings=integration_settings,
                ask_handler=authorize, question_handler=question, tool_settings=tool_settings,
                pdf_vision_handler=pdf_vision_handler,
                pdf_images_enabled=model.supports_image_input,
                video_analysis_handler=video_analysis_handler,
                audio_analysis_handler=audio_analysis_handler,
                audio_analysis_target=audio_target,
                video_analysis_target=video_target, assistant_message_id=assistant.id,
                memory_read_enabled=current_memory_state.read_enabled,
                memory_write_enabled=current_memory_state.write_enabled,
                memory_trust_level=trust_level,
                excluded_memory_content_hashes=excluded_memory_content_hashes,
                model_id=model.id, model_trust_level=trust_level,
                agent_persona_id=identity.persona.id, agent_profile_id=agent_profile_id,
                skill_state=skill_state,
                check_permission=partial(runtime._authorize, db, run, session, root_files=root_files, check_only=True),
                reuse_skill_history=not delegated and session.session_type == "chat" and not run.automation_origin,
                scripted=script_parent is not None,
                approval_resolution=approval_resolution, execution_client=execution_client,
                session_read_cursors=session_read_cursors, one_time_secrets=one_time_secrets,
                run_secret_refs=run_secret_refs,
                task_handler=(
                    partial(
                        run_tasks, runtime, db, run, session, tool_call_id=call.id,
                        tool_settings=tool_settings, tool_names=delegation_tool_names if delegation_tool_names is not None else offered_names,
                        integration_settings=integration_settings, max_tool_calls=max_tool_calls,
                    ) if not delegated else None
                ),
                arguments_edited_handler=partial(
                    run_support._persist_edited_tool_arguments,
                    db, run.id, assistant, serialized_calls, live_tool_calls[assistant.id],
                    index, call, bound_tool.definition if bound_tool else None,
                ) if script_parent is None else record_script_call,
            )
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
                        "argumentKeys": sorted(call.arguments),
                        "executionAgentId": str(run.execution_agent_id) if run.execution_agent_id else None,
                    },
                )
            try:
                if call.name == SCRIPT_TOOL:
                    assert bound_tool is not None

                    async def execute_script_child(child: ToolCall) -> ScriptChildResult:
                        result: list[tuple[Message, str, dict[str, Any]]] = []
                        async with aclosing(execute_one(
                            index, child, parallel=False,
                            script_parent=call.id, child_result=result,
                        )) as execution:
                            await anext(execution, None)
                        message, child_content, child_metadata = result[0]
                        replay_key = None
                        shell_read_only = child.name == "shell_run" and child_metadata.get("shellReadOnly") is True
                        if not shell_read_only and not any(child_metadata.get(key) for key in (
                            "errorCode", "repositoryInstructionsDeferred", "alreadyCompleted",
                        )):
                            child_set = bound_set(child, script_child=True)
                            child_tool = child_set.tools.get(child.name) if child_set else None
                            replay_key = script_mutation_key(child, child_tool.definition if child_tool else None, run, root_files)
                        stop = None
                        if (state.user_denied_batch or superseded or repository_deferred
                                or child_metadata.get("omittedPatchRetry")
                                or (child.name == "apply_patch" and child_metadata.get("errorCode") == "file.omittedContent")):
                            stop = ToolResult(child_content, child_metadata)
                        elif state.repeated_tool_call_limit_reached:
                            stop = ToolResult.error("agent.repeatedToolCall")
                        return ScriptChildResult(message, child_content, child_metadata, replay_key, stop)

                    script = ScriptRound(
                        execute_child=execute_script_child,
                        allowed_names=script_names,
                        trust_level=trust_level,
                        extra_call_budget=(None if max_tool_calls is None else
                                           max_tool_calls - tool_calls_used - state.script_tool_calls_used),
                        restore_arguments=restore_script_arguments,
                        source_review_pending=openscad_source_review_pending,
                    )
                    tool_context.script_handler = script.execute
                    tool_result = await selected_toolset.execute(call, tool_context)
                    state.script_tool_calls_used += script.extra_calls
                elif parallel:
                    handler_started = asyncio.get_running_loop().create_future()
                    tool_context.handler_started = lambda: handler_started.set_result(None)
                    task = asyncio.create_task(selected_toolset.execute(call, tool_context))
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
                    tool_result = await selected_toolset.execute(call, tool_context)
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
            if delegated:
                for attachment in tool_result.attachments:
                    attachment.ephemeral = True
            if tool_context.user_denied:
                if tool_result.metadata.get("errorCode") != "permission.userDenied":
                    tool_result = ToolResult.error("permission.userDenied")
                state.user_denied_batch = True
                user_denied = True
            content = tool_result.content
            metadata = tool_result.metadata
            if metadata.get("privateIntegrationData") is True:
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
                    records=records, projected_messages=projection.messages,
                    model=model, provider=provider, ai_settings=ai_settings,
                    fallback_vision_model=fallback_vision_model,
                    model_trust_level=trust_level, tool_trust_level=tool_trust,
                    analyze_image_batch=analyze_image_batch,
                )
                # Preview bytes are consumed by inline verification, not session artifacts.
                attachments = ()
                file_actions = ()
            if (any(attachment.kind == "image" and not attachment.ephemeral for attachment in attachments)
                    and not model.supports_image_input):
                content += "\n\n[Image saved but not sent to the current text-only model.]"
            ephemeral_output = any(attachment.ephemeral for attachment in attachments)
            for position, attachment in enumerate(attachments):
                if not attachment.ephemeral:
                    continue
                if attachment.kind != "image" or not model.supports_image_input:
                    content += "\n\n[Ephemeral image not sent to this model and not saved.]"
                elif not 0 < len(attachment.data) <= MAX_PROVIDER_IMAGE_BYTES:
                    content += "\n\n[Ephemeral image exceeds the retention budget or is empty; not retained or saved.]"
                else:
                    # ponytail: bounded newest selection, at most eight / 20 MiB per run.
                    image_key = (assistant.id, model_request, call.id, position)
                    previous = ephemeral_images.pop(image_key, None)
                    if previous is not None:
                        previous.data = b""
                    while ephemeral_images and (
                        len(ephemeral_images) >= MAX_PROVIDER_IMAGES
                        or sum(len(item.data) for item in ephemeral_images.values())
                        + len(attachment.data) > MAX_PROVIDER_IMAGE_BYTES
                    ):
                        ephemeral_images.pop(next(iter(ephemeral_images))).data = b""
                    ephemeral_images[image_key] = ProviderImageInput(
                        message_index=0, data=attachment.data,
                        mime_type=attachment.mime_type, trust_level=tool_trust.value,
                        filename=attachment.filename,
                    )
                attachment.data = b""
            attachments = tuple(attachment for attachment in attachments if not attachment.ephemeral)
        if parallel and not read_started:
            await finish_reads()
        if call.name == SCRIPT_TOOL and script_parent is None:
            envelope = finish_script_result(
                script, ToolResult(content, metadata), recorded_tool_calls + state.recorded_tool_calls,
                interrupted_script_actions,
            )
            content, metadata = envelope.content, envelope.metadata
        workflow_repair = (
            call.name == "memory_write"
            or (call.name == "render_openscad" and state.openscad_render_pending)
        )
        # A script wrapper has no repair target. Match its retries at the child call instead.
        repair_key = (
            call_signature if rejected_dispatch is not None else
            tool_repair_key(call, run) if call.name != SCRIPT_TOOL else None
        )
        repairable = repairable_tool_error(call, metadata, workflow=workflow_repair)
        error_code = metadata.get("errorCode")
        empty_script_failure = call.name == SCRIPT_TOOL and (script is None or not script.steps) and (
            error_code in {
                "tool.scriptJavaScriptFailed", "tool.scriptNoProgress", "tool.scriptOutputLimit", "tool.scriptTimedOut",
            } or metadata.get("argumentsRejected") is True
        )
        if empty_script_failure:
            repairable = True
        # The repeated-call guard already bounds omitted-patch repair.
        if (call.name == SCRIPT_TOOL and (script is None or not script.made_progress) and isinstance(error_code, str)
                and rejected_batch_code is None and not metadata.get("omittedPatchRetry") and error_code not in {
                    "permission.denied", "permission.userDenied", "tool.skippedAfterUserDenial", "tool.superseded",
                    "file.omittedContent",
                }):
            state.script_no_progress = True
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
        duration_ms = round((time.monotonic() - started_at) * 1_000) if diagnostics_active and started_at is not None else None
        tool_message, content, metadata = await persist_tool_result(
            db, run, session, call, content=content, metadata=metadata,
            attachments=attachments, file_actions=file_actions,
            trust_level=tool_trust, ephemeral_output=ephemeral_output,
            limits=limits, attachment_service=attachment_service,
            execution_binding=(execution_binding if script_parent is None else
                               {**execution_binding, "scriptParent": script_parent}),
        )
        if diagnostics_active:
            failed_steps = [step for step in script.steps if step["status"] == "error"] if script else []
            schedule_diagnostic_event(
                session.user_id, "tool.completed", component="tool",
                session_id=session.id, run_id=run.id, correlation_id=call.id,
                payload={
                    "name": call.name, "errorCode": metadata.get("errorCode"),
                    "messageId": str(tool_message.id), "resultCharacters": len(content),
                    "attachmentCount": len(attachments), "durationMs": duration_ms, "userDenied": user_denied,
                    **({"scriptParent": script_parent} if script_parent is not None else {}),
                    **({"failedSteps": failed_steps} if failed_steps else {}),
                    **({"argumentsStatus": call.arguments_status}
                       if metadata.get("errorCode") and call.arguments_status is not None else {}),
                    **_diagnostic_tool_error(content, metadata, (
                        DISPATCH_TOOL if rejected_dispatch is not None else bound_tool.definition if bound_tool else None
                    )),
                },
            )
        if call.name != SCRIPT_TOOL:
            state.recorded_tool_calls += 1
            if not error_code and not metadata.get("repositoryInstructionsDeferred") and not metadata.get("alreadyCompleted"):
                state.made_tool_progress = True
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
            "toolDisplay": display, "toolCallId": call.id,
            "output": content[:500], "metadata": metadata,
        })
        if child_result is not None:
            child_result.append((tool_message, content, metadata))
        if error_code == "tool.superseded":
            return
        if metadata.get("repositoryInstructionsDeferred") is True:
            return
        if not isinstance(error_code, str):
            if call.name == "read" and (
                trust_level == TrustLevel.PRIVATE or tool_message.trust_level == TrustLevel.PUBLIC.value
            ):
                state.read_evidence_available = True
            if call.name == "render_openscad" and call.arguments.get("output", "preview") == "preview":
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
        if rejected_batch_code or error_code == "agent.repeatedToolCall":
            pass
        elif error_code in {
            "question.exclusiveCallRequired", "skill.loadMustBeExclusive",
            "executionAgent.exclusiveCallRequired",
        }:
            failed_tool_call_signatures.pop(call_signature, None)
            retried_transient_reads.discard(call_signature)
        elif isinstance(error_code, str):
            # Validation repairs may change metadata; execution retries must change the action.
            failure_signature = validation_signature if error_code == "tool.invalidArguments" else call_signature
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
                    failed_tool_call_signatures.pop(signature, None)
                retried_transient_reads.clear()
            else:
                failed_tool_call_signatures.pop(call_signature, None)
                failed_tool_call_signatures.pop(validation_signature, None)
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
            selected_toolset = bound_set(call)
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

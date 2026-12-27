from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import wakeups
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.error_contract import error_payload
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import (
    ExecutionClient,
    ExecutionClientError,
    WorkspaceStatResult,
    execution_agent_connections,
)
from mato_loop_backend.execution.paths import absolute_path, session_temporary_directory, within
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ChatSession, Message, WebSearchPolicy
from mato_loop_backend.sessions.state import is_session_deleted
from mato_loop_backend.sessions.trust import handoff_model_binding
from mato_loop_backend.settings import (
    AgentProfileUnavailable,
    IntegrationSettings,
    ToolSettings,
    TrustLevel,
    effective_model_pseudonymization,
    effective_model_trust,
    load_agent_profile_tools,
    load_effective_integrations,
)
from mato_loop_backend.settings.effective import filter_agent_profile_integrations
from mato_loop_backend.settings.models import AgentProfile, AgentProfilePermissions
from mato_loop_backend.tools.arguments import (
    DELEGATION_TOOLS,
    QuestionArguments,
    TaskArguments,
    TaskStopArguments,
)
from mato_loop_backend.tools.contracts import ToolResult

if TYPE_CHECKING:
    from mato_loop_backend.agent.runtime import AgentRuntime

MAX_RESULT_CHARACTERS = 12_000
MAX_QUESTION_DEFAULT_CHARACTERS = 500
TASK_RECEIPT_GUIDANCE = "Results arrive automatically. Do not poll or restart."


@dataclass
class ChildTask:
    session_id: UUID
    run_id: UUID
    title: str
    task: asyncio.Task[None]
    reported_instruction_wait: asyncio.Event | None = None
    question_update: dict[str, Any] | None = None
    instruction_id: UUID | None = None


_children: dict[UUID, dict[UUID, ChildTask]] = {}


def has_children(run_id: UUID) -> bool:
    return bool(_children.get(run_id))


def parent_run_for_child(run_id: UUID) -> UUID | None:
    return next((parent_id for parent_id, children in _children.items() if run_id in children), None)


async def wait_for_parent_instruction(
    runtime: type[AgentRuntime], parent_id: UUID, run_id: UUID, questions: QuestionArguments,
) -> None:
    if run_id in runtime._pending_continuations:
        return
    child = _children[parent_id][run_id]
    items = questions.model_dump(mode="json")["questions"]
    defaults_omitted = False
    for item in items:
        # The validated question shape bounds all other strings and list sizes.
        defaults = item["default_answers"]
        item["default_answers"] = [value for value in defaults if len(value) <= MAX_QUESTION_DEFAULT_CHARACTERS]
        defaults_omitted |= len(item["default_answers"]) != len(defaults)
    instruction = asyncio.Event()
    runtime._instruction_waits[run_id] = instruction
    child.question_update = {
        "pendingQuestions": items,
        **({"questionDefaultsOmitted": True} if defaults_omitted else {}),
    }
    runtime._continuation_wakeups.setdefault(parent_id, asyncio.Event()).set()
    try:
        await instruction.wait()
    finally:
        child.question_update = None
        if runtime._instruction_waits.get(run_id) is instruction:
            runtime._instruction_waits.pop(run_id)


def _unreported_instruction(runtime: type[AgentRuntime], child: ChildTask) -> asyncio.Event | None:
    instruction = runtime._instruction_waits.get(child.run_id)
    return instruction if instruction is not child.reported_instruction_wait else None


async def wait_for_work(runtime: type[AgentRuntime], run_id: UUID) -> bool:
    """Resume on child updates, direct input or timeout. Finish if only a cancelled timer remains."""
    from mato_loop_backend.agent.run_support import _publish_run_phase

    tracked = _children.get(run_id, {})
    await _publish_run_phase(
        run_id, "processing_tool", tool="task" if tracked else "schedule_wakeup",
        activityLabel="Subagenten arbeiten" if tracked else "Agent wartet",
    )
    wakeup = runtime._continuation_wakeups.setdefault(run_id, asyncio.Event())
    while True:
        # Producers record state before signaling. Recheck it without yielding
        # after clearing, and never wait again on an already completed signal task.
        wakeup.clear()
        if run_id in runtime._pending_continuations or any(
            _unreported_instruction(runtime, child) is not None for child in tracked.values()
        ):
            return True
        pending = [child.task for child in tracked.values() if not child.task.done()]
        timer = wakeups.pending(run_id)
        if timer and timer.action == "cancel" and not tracked and run_id not in runtime._continuations:
            runtime._cancellable_runs.discard(run_id)
            await _publish_run_phase(run_id, "finalizing")
            return False
        timeout = timer.remaining() if timer and timer.action != "cancel" else None
        if len(pending) < len(tracked) or timeout == 0 or (not pending and timeout is None):
            return True
        signal = asyncio.create_task(wakeup.wait())
        try:
            await asyncio.wait([*pending, signal], timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            signal.cancel()
            await asyncio.gather(signal, return_exceptions=True)


def forget_children(run_id: UUID, children: list[ChildTask]) -> None:
    pending = _children.get(run_id, {})
    for child in children:
        pending.pop(child.run_id, None)
        run_events.unregister_subagent(child.run_id)
    if not pending:
        _children.pop(run_id, None)


async def cancel_children(runtime: type[AgentRuntime], run_id: UUID) -> None:
    children = list(_children.get(run_id, {}).values())
    for child in children:
        if not child.task.done():
            runtime.cancel(child.run_id)
    if children:
        await asyncio.shield(asyncio.gather(*(child.task for child in children), return_exceptions=True))
        forget_children(run_id, children)


async def stop_children_waiting_for_instruction(runtime: type[AgentRuntime], run_id: UUID) -> None:
    # Keep finished records tracked so the parent still receives their results.
    waiting = [child for child in _children.get(run_id, {}).values()
               if child.run_id in runtime._instruction_waits and not child.task.done()]
    for child in waiting:
        runtime.cancel(child.run_id)
    if waiting:
        await asyncio.shield(asyncio.gather(*(child.task for child in waiting), return_exceptions=True))


def permission_snapshot(
    settings: ToolSettings, tool_names: set[str],
    integration_settings: IntegrationSettings | None = None,
) -> dict[str, Any]:
    from mato_loop_backend.permissions.resolution import tool_default_policy
    from mato_loop_backend.tools.catalog import tool_registry
    from mato_loop_backend.tools.context_search import source_available

    integrations = integration_settings or IntegrationSettings()
    # Only permission data belongs here, never integration configuration or credentials.
    return {
        "permissions": settings.permissions.model_dump(mode="json"),
        "agentPermissions": (
            settings._agent_permissions.model_dump(mode="json")
            if settings._agent_permissions is not None else None
        ),
        "delegationEnabled": bool(
            settings._agent_profile and settings._agent_profile.max_subagents > 0
        ),
        "sessionWritePaths": (
            settings._agent_profile.session_write_paths
            if settings._agent_profile is not None else None
        ),
        "temporaryFilesEnabled": settings._temporary_files_enabled,
        "shellPrefixes": settings.shell_prefixes.model_dump(mode="json"),
        "toolNames": sorted(tool_names - DELEGATION_TOOLS),
        "contextSources": [source for source in ("memories", "sessions") if source_available(settings, source)],
        "integrationIds": sorted(str(item.id) for item in integrations.instances if item.enabled),
        "actionDefaults": {
            action.capability: tool_default_policy(settings, action.capability, action.default_policy(settings)).value
            for action in tool_registry.policy_actions(integrations)
            if action.capability != "media.transcribe.audio" or settings.tool_availability.get("transcribe_audio", True)
        },
        "integrationDefaults": {
            str(instance.id): {
                action.capability: action.default_policy(settings).value
                for action in tool_registry.integration_resource_actions(instance)
            }
            for instance in integrations.instances if instance.enabled
        },
    }


def integration_ceiling_ids(snapshot: dict[str, Any] | None) -> list[str] | None:
    if snapshot is None:
        return None
    restrictions = []
    while snapshot is not None:
        ids = snapshot.get("integrationIds", [])
        restrictions.append({value for value in ids if isinstance(value, str)} if isinstance(ids, list) else set())
        snapshot = snapshot.get("offeredCeiling")
    return sorted(set.intersection(*restrictions))


def intersect_snapshots(*snapshots: dict[str, Any]) -> dict[str, Any]:
    layers = []
    for snapshot in snapshots:
        while snapshot is not None:
            layer = {key: value for key, value in snapshot.items() if key != "offeredCeiling"}
            if layer not in layers:
                layers.append(deepcopy(layer))
            snapshot = snapshot.get("offeredCeiling")
    result = layers[-1]
    for layer in reversed(layers[:-1]):
        result = {**layer, "offeredCeiling": result}
    return result


def session_write_paths_ceiling(snapshot: dict[str, Any] | None) -> list[str] | None:
    restrictions = []
    while snapshot is not None:
        paths = snapshot.get("sessionWritePaths")
        if paths is not None:
            restrictions.append(set(paths) if isinstance(paths, list) else set())
        snapshot = snapshot.get("offeredCeiling")
    return sorted(set.intersection(*restrictions)) if restrictions else None


def ceiling_settings(snapshot: dict[str, Any], trust: TrustLevel) -> ToolSettings:
    permissions = AgentProfilePermissions.model_validate(snapshot["permissions"])
    settings = ToolSettings(
        private_permissions=permissions,
        public_permissions=permissions,
        shell_prefixes=snapshot["shellPrefixes"],
    ).select_trust(trust)
    settings._frozen_action_defaults = snapshot["actionDefaults"]
    settings._temporary_files_enabled = snapshot.get("temporaryFilesEnabled", False) is True
    if snapshot["agentPermissions"] is not None:
        settings._agent_permissions = AgentProfilePermissions.model_validate(
            snapshot["agentPermissions"]
        )
    return apply_delegation_ceiling(settings, snapshot.get("offeredCeiling"))


def apply_delegation_ceiling(settings: ToolSettings, snapshot: dict[str, Any] | None) -> ToolSettings:
    settings._delegation_ceiling = snapshot
    settings._temporary_files_enabled &= temporary_files_ceiling(snapshot)
    if snapshot is not None:
        # Aggregate integrations enumerate scoped keys before checking each resource policy.
        # Retain those keys, not old values that could override stricter current defaults.
        ceiling = snapshot
        while ceiling is not None:
            for permissions in (ceiling["permissions"], ceiling["agentPermissions"] or {}):
                for integration_id, resources in permissions.get("resource_policies", {}).items():
                    current = settings.permissions.resource_policies.setdefault(integration_id, {})
                    for resource_key in resources:
                        current.setdefault(resource_key, {})
                for integration_id, resources in permissions.get("resource_availability", {}).items():
                    current = settings.permissions.resource_policies.setdefault(integration_id, {})
                    for resource_key in resources:
                        current.setdefault(resource_key, {})
            ceiling = ceiling.get("offeredCeiling")
    return settings


def temporary_files_ceiling(snapshot: dict[str, Any] | None) -> bool:
    while snapshot is not None:
        if snapshot.get("temporaryFilesEnabled") is not True:
            return False
        snapshot = snapshot.get("offeredCeiling")
    return True


async def delegation_instruction(db: AsyncSession, run: AgentRun) -> Message | None:
    # Live checks use the committed instruction ID. A later run recovers the
    # same cumulative ceiling without rewriting the original task or its grants.
    parent_id = parent_run_for_child(run.id)
    if parent_id is not None:
        instruction_id = _children[parent_id][run.id].instruction_id
        if instruction_id is not None:
            return await db.get(Message, instruction_id)
    if run.status in {"completed", "cancelled", "failed"}:
        latest = await db.scalar(select(Message).where(
            Message.session_id == run.session_id, Message.role == "user",
            Message.provider_data["_matoloop"]["continuationRunId"].as_string() == str(run.id),
            Message.provider_data["_matoloop"]["delegationSource"]["modelId"].as_string().is_not(None),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
        if latest is not None:
            return latest
    return await db.get(Message, run.input_message_id) if run.input_message_id else None


async def delegation_snapshot(
    db: AsyncSession, run: AgentRun, session: ChatSession,
) -> dict[str, Any] | None:
    if session.parent_session_id is None:
        return None
    message = await delegation_instruction(db, run)
    metadata = (message.provider_data or {}).get("_matoloop", {}) if message else {}
    snapshot = metadata.get("delegationCeiling")
    if not isinstance(snapshot, dict):
        from mato_loop_backend.agent.run_contracts import AgentRunError

        raise AgentRunError("tool.unavailable")
    return snapshot


async def apply_delegated_continuation(
    runtime: type[AgentRuntime], db: AsyncSession, run: AgentRun, session: ChatSession,
) -> bool:
    from mato_loop_backend.agent.run_contracts import AgentRunError

    message = await delegation_instruction(db, run)
    metadata = (message.provider_data or {}).get("_matoloop", {}) if message else {}
    if (metadata.get("continuationRunId") != str(run.id) or message.session_id != session.id
            or metadata.get("delegationSource", {}).get("sessionId") != str(session.parent_session_id)):
        raise AgentRunError("session.runInactive")
    source = metadata["delegationSource"]
    # A correction narrows the ceiling, but cannot reroute an independent run.
    original = await db.get(Message, run.input_message_id)
    if original is None or original.session_id != session.id:
        raise AgentRunError("session.runInactive")
    original_host = (original.provider_data or {}).get("_matoloop", {})
    if original_host.get("subagentModelId"):
        await db.commit()
        return False
    model_id = UUID(source["modelId"])
    session.model_config_id = model_id
    session.reasoning_effort = source["reasoningEffort"]
    policy_changed = original_host.get("virtualModelId") != metadata.get("virtualModelId")
    if policy_changed:
        original.provider_data = {**original.provider_data, "_matoloop": {
            **original_host, "virtualModelId": metadata.get("virtualModelId"),
        }}
    changed = policy_changed or (run.model_config_id, run.trust_level, run.pseudonymization_enabled) != (
        model_id, message.trust_level, source["pseudonymizationEnabled"],
    )
    if changed:
        run.model_config_id = model_id
        run.model_name = source["modelName"]
        run.trust_level = message.trust_level
        run.pseudonymization_enabled = source["pseudonymizationEnabled"]
        await runtime._prepare_run(db, run, keep_transaction=True)
    await db.commit()
    return changed


async def permission_origin(db: AsyncSession, session: ChatSession) -> ChatSession:
    if session.parent_session_id is None:
        return session
    parent = await db.get(ChatSession, session.parent_session_id)
    if parent is None or parent.user_id != session.user_id or parent.parent_session_id is not None:
        from mato_loop_backend.agent.run_contracts import AgentRunError

        raise AgentRunError("session.notFound")
    return parent


def provenance(session: ChatSession) -> dict[str, str]:
    return (
        {"subagentSessionId": str(session.id), "subagentTitle": session.title}
        if session.parent_session_id is not None else {}
    )


def input_file_binding(run: AgentRun, session: ChatSession) -> dict[str, str | None]:
    return {
        "agentId": str(run.execution_agent_id),
        "profileId": str(run.agent_profile_id or session.agent_profile_id),
        "trustLevel": run.trust_level,
    }


async def validate_input_files(
    runtime: type[AgentRuntime], db: AsyncSession, parent: AgentRun, session: ChatSession,
    paths: set[str], tool_names: set[str],
) -> ToolResult | None:
    from mato_loop_backend.permissions.policy import (
        PermissionDecision,
        execution_directory_permission,
    )
    from mato_loop_backend.providers.base import ToolCall

    if not paths:
        return None
    agent_id = parent.execution_agent_id
    if agent_id is None or "read" not in tool_names:
        return ToolResult.error("tool.unavailable")
    generation = execution_agent_connections.generation(agent_id)
    info = execution_agent_connections.system_info(agent_id)
    if info is None or info.temporary_directory is None:
        return ToolResult.error("executionAgent.unavailable")
    root = session_temporary_directory(info.temporary_directory, session.id)
    roots = RootFileService(session.id, run_id=parent.id, project_id=session.project_id, user_id=session.user_id)
    client = ExecutionClient(agent_id, frozenset(parent.execution_operations or []), expected_generation=generation)
    for path in sorted(paths):
        try:
            if not within(absolute_path(path), root) or within(root, path):
                return ToolResult.error("file.invalidPath")
            request = execution_directory_permission(agent_id, path, capability="filesystem.read", action_kind="read")
            decision = await runtime._authorize(
                db, parent, session, ToolCall(id="task-input", name="read", arguments={"root": "workspace", "path": path}),
                request, roots, check_only=True,
            )
            if decision != PermissionDecision.ALLOW:
                return ToolResult.error("permission.denied")
            stat = await client.request("filesystem.stat", {"path": path}, WorkspaceStatResult)
        except ValueError:
            return ToolResult.error("file.invalidPath")
        except ExecutionClientError as exc:
            return ToolResult.error(exc.code)
        if stat.path != path or stat.kind != "file":
            return ToolResult.error("file.notAFile")
    return None


async def run_task(
    runtime: type[AgentRuntime],
    db: AsyncSession,
    parent: AgentRun,
    session: ChatSession,
    task: TaskArguments | TaskStopArguments,
    *,
    tool_call_id: str,
    tool_settings: ToolSettings,
    tool_names: set[str],
    integration_settings: IntegrationSettings | None = None,
    max_tool_calls: int | None,
) -> ToolResult:
    tool_name = "task_stop" if isinstance(task, TaskStopArguments) else "task"

    def available(settings: ToolSettings, profile: AgentProfile | None) -> bool:
        return bool(
            profile and profile.can_delegate()
            and profile.tool_availability.get(tool_name, True)
            and settings.tool_availability.get("task", True)
            and settings.tool_availability.get(tool_name, True)
        )

    if (session.parent_session_id is not None or tool_name not in tool_names
            or not available(tool_settings, tool_settings._agent_profile)):
        return ToolResult.error("tool.unavailable")
    paths = set(task.input_files) if isinstance(task, TaskArguments) else set()
    if paths and (error := await validate_input_files(runtime, db, parent, session, paths, tool_names)) is not None:
        return error
    offered_snapshot = permission_snapshot(tool_settings, tool_names, integration_settings)
    input_message = await db.get(Message, parent.input_message_id) if parent.input_message_id else None
    input_metadata = (input_message.provider_data or {}).get("_matoloop", {}) if input_message else {}
    active_file = deepcopy(input_metadata.get("activeFile"))
    # Flush dirty parent input/tool metadata and release locks before children can ask for grants.
    commit = asyncio.create_task(db.commit())
    try:
        await asyncio.shield(commit)
    except asyncio.CancelledError:
        await commit
        raise

    async def admit() -> ToolResult | ChildTask:
        async with AsyncSessionFactory() as child_db:
            current_tools, profile = await load_agent_profile_tools(
                child_db, session.user_id, parent.agent_profile_id or session.agent_profile_id,
                TrustLevel(parent.trust_level),
            )
            if profile is None or not available(current_tools, profile):
                raise AgentProfileUnavailable
            current_integrations = filter_agent_profile_integrations(
                await load_effective_integrations(child_db, session.user_id), profile,
                allowed_ids=integration_ceiling_ids(offered_snapshot),
            )
            snapshot = permission_snapshot(
                current_tools,
                {name for name in tool_names if current_tools.tool_availability.get(name, True)},
                current_integrations,
            )
            # Keep both policy layers: scoped overrides and shell prefixes cannot widen the old offer.
            snapshot = intersect_snapshots(snapshot, offered_snapshot)
            # Serialize admission for the whole main session, including resumed children.
            await child_db.execute(select(ChatSession.id).where(ChatSession.id == session.id).with_for_update())
            if await is_session_deleted(child_db, session):
                return ToolResult.error("session.inTrash")
            if paths and "read" not in snapshot["toolNames"]:
                return ToolResult.error("tool.unavailable")
            child_session = previous = None
            if task.session_id is not None:
                child_session = await child_db.get(ChatSession, task.session_id)
                if (child_session is None or child_session.user_id != session.user_id
                        or child_session.parent_session_id != session.id):
                    return ToolResult.error("session.notFound")
                if await is_session_deleted(child_db, child_session):
                    return ToolResult.error("session.inTrash")
                previous = await child_db.scalar(select(AgentRun).where(
                    AgentRun.session_id == child_session.id,
                    AgentRun.parent_run_id.is_(None),
                ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1))
                if previous is None:
                    return ToolResult.error("session.runInactive")
            active_states = {"queued", "running", "waiting_approval", "waiting_input"}
            active = previous is not None and previous.status in active_states
            if active and previous.id not in _children.get(parent.id, {}):
                return ToolResult.error("session.runInactive")
            if isinstance(task, TaskStopArguments):
                if not active:
                    return ToolResult.error("session.runInactive")
                tracked = _children[parent.id][previous.id]
                runtime.cancel(previous.id)
                return tracked

            if previous is not None:
                old_ceiling = dict(await delegation_snapshot(child_db, previous, child_session))
                if paths:
                    if active:
                        return ToolResult.error(
                            "tool.invalidArguments", field="input_files",
                            params={"reason": "Pass input files when starting a child run."},
                        )
                    # These files were authorized anew for the current model, not carried over.
                    prior = input_file_binding(previous, child_session)
                    current = input_file_binding(parent, session)
                    if any(prior[key] != current[key] for key in ("agentId", "profileId")):
                        return ToolResult.error("permission.denied")
                    if "read" not in old_ceiling["toolNames"]:
                        return ToolResult.error("tool.unavailable")
            if not active:
                count = await child_db.scalar(select(func.count()).select_from(AgentRun).join(
                    ChatSession, ChatSession.id == AgentRun.session_id,
                ).where(
                    ChatSession.parent_session_id == session.id,
                    ChatSession.user_id == session.user_id,
                    AgentRun.status.in_(active_states),
                )) or 0
                if count >= profile.max_subagents:
                    return ToolResult.error("agent.subagentLimitReached", params={
                        "available": 0, "maximum": profile.max_subagents,
                    })
            from mato_loop_backend.agent.adaptive import (
                apply_run_target,
                virtual_model_id,
                virtual_target,
            )
            from mato_loop_backend.agent.run_support import _model_for_id, _provider_for_model
            from mato_loop_backend.providers.adaptive_config import model_reasoning_profile
            from mato_loop_backend.providers.settings_service import model_reference_available
            from mato_loop_backend.settings import apply_session_ai, load_effective_ai

            session_ai = apply_session_ai(await load_effective_ai(child_db, session.user_id), session, parent.agent_profile_id or session.agent_profile_id)
            apply_run_target(session_ai, parent, input_metadata)
            # Validate the delegating model even when the child uses a different one.
            virtual_id = virtual_model_id(input_metadata)
            model = virtual_target(session_ai, virtual_id, _model_for_id(session_ai, parent.model_config_id))
            provider = _provider_for_model(session_ai, model) if model else None
            if provider is None or not model.supports_tools:
                return ToolResult.error("session.modelUnavailable", field="session_id")
            if (effective_model_trust(provider, model) != parent.trust_level
                    or effective_model_pseudonymization(provider, model) != parent.pseudonymization_enabled):
                return ToolResult.error("session.queueContextChanged", field="session_id")
            model_id, model_name = parent.model_config_id, parent.model_name
            effort = session_ai.reasoning_effort
            trust, protected = parent.trust_level, parent.pseudonymization_enabled
            selection = {}
            override = session_ai.subagent_model_id
            route = input_metadata.get("adaptive")
            inherit_adaptive = override is None and session_ai.subagent_inheritance != "active" and route is not None
            # Use the virtual model that routed this run, not a possibly changed chat default.
            if not active and inherit_adaptive:
                if route.get("targetId") != str(parent.model_config_id):
                    return ToolResult.error("session.queueContextChanged", field="session_id")
                try:
                    override = UUID(str(route.get("virtualId")))
                except ValueError:
                    return ToolResult.error("session.queueContextChanged", field="session_id")
            if not active and override:
                if not model_reference_available(session_ai, "subagent_model_id", override):
                    return ToolResult.error("session.modelUnavailable", field="session_id")
                model = _model_for_id(session_ai, override)
                provider = _provider_for_model(session_ai, model) if model else None
                if provider is None:
                    return ToolResult.error("session.modelUnavailable", field="session_id")
                if provider.adapter_type == "adaptive":
                    binding = handoff_model_binding(model, provider)
                    if inherit_adaptive and input_metadata.get("adaptiveBinding", binding) != binding:
                        return ToolResult.error("session.queueContextChanged", field="session_id")
                    selection["adaptiveBinding"] = binding
                elif inherit_adaptive:
                    return ToolResult.error("session.queueContextChanged", field="session_id")
                model_id, model_name = model.id, model.name or model.model_id
                reasoning = model_reasoning_profile(provider, model)
                effort = reasoning.default_effort if reasoning else model.reasoning_effort
                trust = effective_model_trust(provider, model).value
                protected = effective_model_pseudonymization(provider, model)
                selection["subagentModelId"] = str(model.id)
            storage = SessionStorage()
            created = committed = False
            reservation = None
            if active:
                reservation = runtime.reserve_continuation(previous.id, queued=previous.status == "queued")
                if reservation is None:
                    return ToolResult.error("session.runInactive")
            try:
                child_run_id = previous.id if active else uuid4()
                input_files = sorted(paths)
                if input_files:
                    snapshot["delegatedInputFiles"] = {
                        **input_file_binding(parent, session),
                        "runId": str(child_run_id),
                        "paths": input_files,
                    }
                if child_session is None:
                    last_index = await child_db.scalar(select(func.max(ChatSession.spawn_index)).where(
                        ChatSession.spawned_by_run_id == parent.id,
                    ))
                    child_session = ChatSession(
                        id=uuid4(), user_id=session.user_id,
                        session_type="chat", title=task.description,
                        title_generation_status="skipped", project_id=session.project_id,
                        parent_session_id=session.id, spawned_by_run_id=parent.id,
                        spawned_by_tool_call_id=tool_call_id, spawn_index=0 if last_index is None else last_index + 1,
                        agent_profile_id=parent.agent_profile_id or session.agent_profile_id,
                        model_config_id=model_id,
                        trust_level=session.trust_level,
                        reasoning_effort=effort,
                        preferred_execution_agent_id=parent.execution_agent_id,
                        current_directory=parent.current_directory_snapshot,
                        memory_mode="disabled",
                        web_search_policy=(
                            WebSearchPolicy.DISABLED.value
                            if session.web_search_policy == WebSearchPolicy.DISABLED
                            else WebSearchPolicy.AVAILABLE.value
                        ),
                    )
                    child_db.add(child_session)
                    await child_db.flush()
                    created = True
                    await asyncio.to_thread(
                        storage.provision, child_session.id, child_session.project_id,
                        user_id=child_session.user_id,
                    )
                else:
                    existing_inputs = old_ceiling.pop("delegatedInputFiles", None)
                    if active and existing_inputs and previous.trust_level == parent.trust_level:
                        snapshot["delegatedInputFiles"] = existing_inputs
                    snapshot["toolNames"] = sorted(set(snapshot["toolNames"]) & set(old_ceiling["toolNames"]))
                    snapshot = intersect_snapshots(snapshot, old_ceiling)
                    snapshot["integrationIds"] = integration_ceiling_ids(snapshot)
                    if not active:
                        child_session.model_config_id = model_id
                        child_session.reasoning_effort = effort
                prompt = task.prompt
                if input_files:
                    prompt += "\n\nRead-only input files on the selected computer: " + json.dumps(input_files, ensure_ascii=False)
                message = Message(
                    id=uuid4(), session_id=child_session.id, role="user", content=prompt,
                    trust_level=parent.trust_level, source_type="app",
                    provider_data={"_matoloop": {
                        **(selection if not active else {}),
                        **({"virtualModelId": virtual_id} if virtual_id and not selection else {}),
                        "delegationCeiling": snapshot,
                        "delegationSource": {
                            "sessionId": str(session.id), "runId": str(parent.id), "toolCallId": tool_call_id,
                            **({"modelId": str(parent.model_config_id), "modelName": parent.model_name,
                                "pseudonymizationEnabled": parent.pseudonymization_enabled,
                                "reasoningEffort": session_ai.reasoning_effort} if active else {}),
                        },
                        "maxToolCallsByRun": {str(child_run_id): max_tool_calls},
                        **({"continuationRunId": str(previous.id)} if active else {}),
                        **({"activeFile": deepcopy(active_file)} if active_file is not None else {}),
                    }},
                )
                child_db.add(message)
                if not active:
                    source = previous or parent
                    child = AgentRun(
                        id=child_run_id, session_id=child_session.id, parent_run_id=None,
                        automation_origin=bool(parent.automation_origin),
                        input_message_id=message.id, status="queued",
                        agent_profile_id=child_session.agent_profile_id,
                        model_config_id=model_id, model_name=model_name,
                        trust_level=trust, pseudonymization_enabled=protected,
                        execution_agent_id=source.execution_agent_id,
                        execution_agent_revision=source.execution_agent_revision,
                        current_directory_snapshot=source.current_directory_snapshot,
                        execution_operations=list(source.execution_operations or []),
                    )
                    await child_db.flush()
                    child_db.add(child)
                await child_db.commit()
                committed = True
                if active:
                    tracked = _children[parent.id][previous.id]
                    tracked.instruction_id = message.id
                    return tracked
            except BaseException:
                await child_db.rollback()
                if created:
                    await asyncio.to_thread(
                        storage.remove_session, child_session.id, child_session.project_id
                    )
                raise
            finally:
                if reservation is not None:
                    runtime.finish_continuation(previous.id, reservation, accepted=committed)
            # No await between the durable checkpoint and registering the scheduled child.
            run_events.register_subagent(child.id, parent.id, {
                "sessionId": str(child_session.id), "runId": str(child.id),
                "title": child_session.title, "status": "queued",
                "spawnIndex": child_session.spawn_index, "toolCallId": tool_call_id,
            })
            tracked = ChildTask(child_session.id, child.id, child_session.title, runtime._schedule_run(child))
            _children.setdefault(parent.id, {})[child.id] = tracked
            # Even a fast child delivers its result once through deliver_updates().
            return ToolResult.json({
                "sessionId": str(child_session.id), "runId": str(child.id),
                "description": child_session.title, "status": "queued",
                "guidance": TASK_RECEIPT_GUIDANCE,
            })

    startup = asyncio.create_task(admit())
    try:
        try:
            admitted = await asyncio.shield(startup)
        except asyncio.CancelledError:
            await startup
            raise
        if isinstance(admitted, ToolResult):
            return admitted
        if isinstance(task, TaskStopArguments):
            await asyncio.shield(asyncio.gather(admitted.task, return_exceptions=True))
        result = await task_results([admitted], parent_trust=parent.trust_level)
        [receipt] = json.loads(result.content)["tasks"]
        if isinstance(task, TaskArguments):
            receipt["messageDelivered"] = True
        if receipt["status"] in {"completed", "failed", "cancelled"}:
            forget_children(parent.id, [admitted])
        else:
            receipt["guidance"] = TASK_RECEIPT_GUIDANCE
        return ToolResult.json(receipt, metadata=result.metadata, trust_level=result.trust_level)
    except AgentProfileUnavailable:
        return ToolResult.error("agentProfile.selectedUnavailable")
    except BaseException:
        await cancel_children(runtime, parent.id)
        raise


async def task_results(
    children: list[ChildTask], *, parent_update: bool = False, parent_trust: str | None = None,
) -> ToolResult:
    from mato_loop_backend.agent.runtime import AgentRuntime

    results = []
    private_update = parent_trust == TrustLevel.PRIVATE
    async with AsyncSessionFactory() as result_db:
        for tracked in children:
            session_id, run_id, title = tracked.session_id, tracked.run_id, tracked.title
            child = await result_db.get(AgentRun, run_id)
            child_session = await result_db.get(ChatSession, session_id)
            status = child.status if child is not None else "failed"
            private_child = child is None or child.trust_level != TrustLevel.PUBLIC
            # A resumed child can use earlier integration results. Label this update, not the parent session.
            private_update |= (private_child or child_session is None or child_session.trust_level == TrustLevel.PRIVATE
                               or bool(child_session.private_integration_data_used))
            message = (
                await result_db.get(Message, child.result_message_id)
                if child is not None and child.result_message_id and status in {"completed", "failed", "cancelled"} else None
            )
            if message is not None and (message.session_id != session_id or message.role != "assistant"):
                message = None
            content = message.content if message is not None else ""
            metadata = (message.provider_data or {}).get("_matoloop", {}) if message else {}
            cause = (child.error if child is not None else "agent.failed") or metadata.get("completionCause")
            if status in {"failed", "cancelled"} and not cause:
                cause = "agent.failed"
            evidence = []
            if cause and (parent_trust == TrustLevel.PRIVATE or not private_child):
                tools = list((await result_db.scalars(
                    select(Message).where(
                        Message.session_id == session_id,
                        Message.role == "tool",
                        func.coalesce(Message.provider_data["_matoloop"]["errorCode"].as_string(), "").not_in((
                            "agent.toolCallLimitReached", "agent.outputLimitReached",
                            "agent.repeatedToolCall", "tool.skippedAfterUserDenial",
                        )),
                    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(6)
                )).all())
                for tool in reversed(tools):
                    # The same child session may contain earlier private segments.
                    if parent_trust != TrustLevel.PRIVATE and tool.trust_level != TrustLevel.PUBLIC:
                        continue
                    tool_metadata = (tool.provider_data or {}).get("_matoloop", {})
                    evidence.append({
                        "messageId": str(tool.id), "toolCallId": tool.tool_call_id,
                        "tool": tool_metadata.get("toolName"),
                        "result": tool.content[:1_200], "truncated": len(tool.content) > 1_200,
                        "fileActions": tool_metadata.get("fileActions", [])[:6],
                        "errorCode": tool_metadata.get("errorCode"),
                    })
            instruction = AgentRuntime._instruction_waits.get(run_id)
            question_update = tracked.question_update if instruction is not None else None
            results.append({
                "sessionId": str(session_id), "runId": str(run_id), "description": title,
                "status": status,
                "resultMessageId": str(message.id) if message is not None else None,
                "result": content[:MAX_RESULT_CHARACTERS],
                "truncated": len(content) > MAX_RESULT_CHARACTERS,
                "errorCode": cause,
                **({"awaitingInstruction": True} if instruction is not None else {}),
                **(question_update if parent_update and question_update is not None else {}),
                **({"cause": error_payload(cause)["error"], "lastToolResults": evidence} if cause else {}),
            })
            # Tool results are user-visible. Send actual questions only in the
            # parent model's host update and acknowledge those after its commit.
            if not parent_update and question_update is None:
                tracked.reported_instruction_wait = instruction
    return ToolResult.json({"tasks": results}, trust_level=TrustLevel.PRIVATE if private_update else TrustLevel.PUBLIC)


async def deliver_updates(db: AsyncSession, parent: AgentRun, session: ChatSession) -> None:
    from mato_loop_backend.agent.runtime import AgentRuntime

    updates = [(child, instruction) for child in _children.get(parent.id, {}).values() if (
        (instruction := _unreported_instruction(AgentRuntime, child)) is not None or child.task.done()
    )]
    if not updates:
        return
    children = [child for child, _ in updates]
    completed = [child for child in children if child.task.done()]
    result = await task_results(children, parent_update=True, parent_trust=parent.trust_level)
    message = Message(
        id=uuid4(), session_id=session.id, role="assistant",
        content="Aktualisierungen delegierter Aufgaben sind eingetroffen.",
        trust_level=result.trust_level, created_at=datetime.now(UTC), attachments=[],
        provider_data={"_matoloop": {
            "origin": "host", "runId": str(parent.id),
            "agentProfileId": str(parent.agent_profile_id) if parent.agent_profile_id else None,
            "continuationSegment": True, "subagentResults": json.loads(result.content),
        }},
    )
    db.add(message)
    await db.commit()
    for child, instruction in updates:
        child.reported_instruction_wait = instruction
    forget_children(parent.id, completed)
    from mato_loop_backend.sessions.serialization import message_payload

    await run_events.publish(parent.id, {"type": "message.completed", "message": message_payload(message)})

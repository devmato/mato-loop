from __future__ import annotations

import asyncio
import hmac
import json
import re
import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select

import mato_loop_backend.files.access as files_access
import mato_loop_backend.tools.access as tools_access
import mato_loop_backend.tools.administrator as administrator
from mato_loop_backend.error_contract import error_payload
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import (
    DirectoryResult,
    ExecutionClientError,
    ProcessResult,
    ShellInspectResult,
    SystemInfoResult,
)
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.execution.protocol import (
    INTERACTIVE_SHELL_RUN_OPERATION,
    MAX_REQUEST_BYTES,
    RequestMessage,
)
from mato_loop_backend.execution.shell_jobs import (
    BackgroundSource,
    LiveShellJob,
    matching_background_job,
    register,
)
from mato_loop_backend.execution.terminals import ShellOutput, terminal_coordinator
from mato_loop_backend.models import AgentRun, ExecutionAgent, ShellJob, UserAccount
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    administrator_permission,
    execution_agent_select_permission,
    execution_agents_list_permission,
    shell_command_permissions,
    system_info_permission,
)
from mato_loop_backend.tools.actions import (
    _EXECUTION_AGENT_SELECT,
    _EXECUTION_AGENTS_LIST,
    _SHELL_DELETE,
    _SHELL_READ,
    _SHELL_WRITE,
    _SYSTEM_INFO,
    ApprovalEditField,
)
from mato_loop_backend.tools.arguments import (
    ChangeDirectoryArguments,
    ListExecutionAgentsArguments,
    SelectExecutionAgentArguments,
    ShellRunArguments,
    SystemInfoArguments,
)
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition as ToolDefinition
from mato_loop_backend.tools.contracts import ToolResult as ToolResult
from mato_loop_backend.tools.process_output import redact_process_output
from mato_loop_backend.tools.secrets import (
    discard_sudo_reference,
    effective_sudo_reference,
    resolve_secret_refs,
)

_JOB_ENV_KEY = secrets.token_bytes(32)


async def _get_system_info(
    _arguments: SystemInfoArguments, context: ToolContext
) -> ToolResult:
    client = files_access.workspace_client(context)
    if not await tools_access.allow(context, system_info_permission(client.agent_id)):
        return ToolResult.error("permission.denied")
    await context.db.commit()
    result = await client.request(
        "system.info",
        {"currentDirectory": client.current_directory} if client.current_directory else {},
        SystemInfoResult,
    )
    return ToolResult.json(result.model_dump(mode="json", by_alias=True))


async def _list_execution_agents(
    _arguments: ListExecutionAgentsArguments, context: ToolContext,
) -> ToolResult:
    if not await tools_access.allow(context, execution_agents_list_permission(context.session.user_id)):
        return ToolResult.error("permission.denied")
    agents = (await context.db.scalars(select(ExecutionAgent).where(
        ExecutionAgent.user_id == context.session.user_id,
        ExecutionAgent.revoked_at.is_(None),
    ).order_by(ExecutionAgent.created_at, ExecutionAgent.id))).all()
    integrations = await context.configured_integrations()
    return ToolResult.json({"items": [
        {"id": str(agent.id), "alias": agent.display_name, "platform": agent.platform,
         "connected": execution_agent_connections.is_connected(agent.id),
         "selected": agent.id == context.session.preferred_execution_agent_id,
         "integrations": [
             {"type": item.integration_type, "name": item.name}
             for item in integrations.instances
             if item.enabled and item.execution_agent_id == agent.id
         ]}
        for agent in agents
    ]})


async def _workspace_run(context: ToolContext, *, for_update: bool = True) -> AgentRun:
    from mato_loop_backend.agent.session_settings import apply_run_session_settings
    from mato_loop_backend.sessions.service import SessionServiceError

    if for_update:
        await context.db.execute(
            select(UserAccount.id).where(UserAccount.id == context.session.user_id).with_for_update(key_share=True)
        )
    await context.db.refresh(context.session, with_for_update=for_update)
    run = await context.db.get(AgentRun, context.run_id, populate_existing=True)
    if run is None:
        raise SessionServiceError(409, "tool.unavailable")
    apply_run_session_settings(context.session, run)
    return run


async def _select_execution_agent(
    arguments: SelectExecutionAgentArguments, context: ToolContext,
) -> ToolResult:
    if context.session.session_type != "chat" or context.session.parent_session_id is not None:
        return ToolResult.unavailable("main_chat_required")
    target_query = select(ExecutionAgent).where(
        ExecutionAgent.id == arguments.agent_id,
        ExecutionAgent.user_id == context.session.user_id,
        ExecutionAgent.revoked_at.is_(None),
    )
    agent = await context.db.scalar(target_query)
    if agent is None:
        return ToolResult.error("executionAgent.notFound")
    if agent.id == context.session.preferred_execution_agent_id:
        return ToolResult.json({"id": str(agent.id), "alias": agent.display_name, "selected": True})
    if not await tools_access.allow(context, execution_agent_select_permission(agent.id, agent.display_name)):
        return ToolResult.error("permission.denied")
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.agent.session_settings import apply_run_session_settings
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        remember_computer_directory,
        resolve_computer_switch,
    )

    # Revalidate after approval; the target or its connection may have changed while waiting.
    target_query = target_query.execution_options(populate_existing=True)
    agent = await context.db.scalar(target_query)
    if agent is None or execution_agent_connections.snapshot(agent.id) is None:
        return ToolResult.error("executionAgent.unavailable")
    revision = agent.revision
    generation = execution_agent_connections.generation(agent.id)
    try:
        # A slow filesystem probe must not block message submission or session edits.
        run = await _workspace_run(context, for_update=False)
        source = (run.execution_agent_id, run.current_directory_snapshot, context.session.coding_workspace)
        target_key = str(arguments.agent_id)
        remembered_directory = (context.session.computer_directories or {}).get(target_key)
        directory, _, _ = await resolve_computer_switch(
            context.db, context.session.user_id, arguments.agent_id, *source,
            remembered_directory=remembered_directory,
        )
        run = await _workspace_run(context)
    except SessionServiceError as exc:
        return ToolResult.error(exc.code, field=exc.field)
    if (source != (run.execution_agent_id, run.current_directory_snapshot, context.session.coding_workspace)
            or remembered_directory != (context.session.computer_directories or {}).get(target_key)):
        return ToolResult.error("approval.targetChanged")
    agent = await context.db.scalar(target_query.with_for_update(read=True))
    snapshot = execution_agent_connections.snapshot(arguments.agent_id)
    if agent is None or snapshot is None:
        return ToolResult.error("executionAgent.unavailable")
    if agent.revision != revision or execution_agent_connections.generation(agent.id) != generation:
        return ToolResult.error("approval.targetChanged")
    computer_directories = remember_computer_directory(
        context.session.computer_directories, run.execution_agent_id, run.current_directory_snapshot,
    )
    run.execution_agent_id = agent.id
    run.execution_agent_revision = agent.revision
    run.current_directory_snapshot = directory
    run.execution_operations = sorted(snapshot)
    if (settings := AgentRuntime._session_settings.get(run.id)) is not None:
        settings.computer_directories = computer_directories
    if not apply_run_session_settings(context.session, run):
        context.session.computer_directories = computer_directories
        context.session.preferred_execution_agent_id = agent.id
        context.session.control_center = {
            key: value for key, value in (context.session.control_center or {}).items()
            if key != "terminal_auto_attach"
        }
        context.session.current_directory = directory
    await context.db.flush()
    return ToolResult.json({
        "id": str(agent.id), "alias": agent.display_name, "currentDirectory": directory,
        "selected": True,
        "instruction": "The selected computer changed. Files on the previous computer were not transferred. Use their recorded computer binding.",
    }, metadata={"executionAgentChanged": True})


async def _change_directory(
    arguments: ChangeDirectoryArguments, context: ToolContext
) -> ToolResult:
    client = files_access.workspace_client(context)
    path = files_access.execution_path(context, arguments.path)
    await context.db.commit()
    result = await client.request(
        "filesystem.resolve",
        {"path": path},
        DirectoryResult,
    )
    assert isinstance(result, DirectoryResult)
    if result.path == client.current_directory:
        return ToolResult.json({"currentDirectory": result.path})
    if not await files_access.directory_allowed(
        context,
        result.path,
        ask=True,
        changes_directory=True,
    ):
        return ToolResult.error("permission.denied")
    from mato_loop_backend.sessions.service import SessionServiceError

    try:
        run = await _workspace_run(context)
    except SessionServiceError as exc:
        return ToolResult.error(exc.code)
    run.current_directory_snapshot = result.path
    from mato_loop_backend.agent.session_settings import apply_run_session_settings

    if not apply_run_session_settings(context.session, run):
        context.session.current_directory = result.path
    client.current_directory = result.path
    await context.db.flush()
    return ToolResult.json({"currentDirectory": result.path})


def _standalone_search(command: str, inspection: ShellInspectResult | None) -> bool:
    if not inspection or not inspection.analysis_complete or not inspection.read_only or len(inspection.commands) != 1:
        return False
    # Inspection tokens omit shell operators such as negation and redirection.
    tokens = inspection.commands[0].tokens
    if command.split(maxsplit=1)[:1] != tokens[:1] or any(c in command for c in "\r\n;|&!<>()$`#*?[]{}~"):
        return False
    # Only ordinary search options, never quiet modes or external helpers.
    match tokens:
        case ["grep", *args]:
            short_flags = r"-[niFwHErR]+"
        case ["rg", *args] | ["git", "grep", *args]:
            short_flags = r"-[niFwH]+"
        case _:
            return False
    return any(not arg.startswith("-") for arg in args) and all(
        not arg.startswith("-") or re.fullmatch(short_flags, arg)
        or arg in {"--", "-e", "--fixed-strings", "--ignore-case", "--line-number"}
        for arg in args
    )


async def _capture_process(
    context: ToolContext,
    operation: str,
    arguments: dict[str, Any],
    *,
    requested_arguments: dict[str, Any],
    executed_arguments: dict[str, Any],
    redacted_values: tuple[str, ...] = (),
    inspection: ShellInspectResult | None = None,
    execution: ShellOutput,
    job: LiveShellJob | None = None,
) -> ToolResult:
    output = {"stdout": "", "stderr": ""}
    published_output = dict(output)
    consumed_output = {"stdout": 0, "stderr": 0}
    client = files_access.workspace_client(context)
    async with terminal_coordinator.capture_shell_output(
        user_id=context.session.user_id,
        session_id=context.session.id,
        agent_id=client.agent_id,
        tool_call_id=context.tool_call.id,
        execution=execution,
    ) as display:
        command = arguments["arguments"]["command"] if operation == "administrator.run" else arguments["command"]
        for secret in sorted(set(redacted_values), key=len, reverse=True):
            if secret:
                command = command.replace(secret, "[redacted]")
        prefix = "sudo " if operation == "administrator.run" else "$ "
        await display(f"\n{prefix}{command}\n")

        async def emit(channel: str, text: str) -> None:
            await display(text)
            if job is None or not job.detached.is_set():
                await run_events.publish(context.run_id, {
                    "type": "process.output", "toolCallId": context.tool_call.id,
                    "stream": channel, "delta": text,
                })

        async def publish(event: Any) -> None:
            channel = event.event
            output[channel] += event.data
            text = redact_process_output(
                {channel: output[channel][consumed_output[channel]:]}, redacted_values, complete=False,
            )[channel]
            if text:
                consumed_output[channel] = max(output[channel].rfind("\n"), output[channel].rfind("\r")) + 1
                published_output[channel] += text
                if job:
                    job.set_output(dict(published_output))
                await emit(channel, text)

        result = None
        try:
            result = await client.request(
                operation, arguments, ProcessResult,
                timeout=None if operation == INTERACTIVE_SHELL_RUN_OPERATION and arguments.get("timeoutSeconds") is None else 3_610,
                on_event=publish,
                **({"request_id": job.row.id, "on_dispatched": job.ready.set} if job else {}),
            )
            assert isinstance(result, ProcessResult)
        finally:
            truncated = (result.stdout_truncated or result.stderr_truncated) if result else bool(redacted_values)
            safe_output = redact_process_output(output, redacted_values, truncated=truncated)
            no_matches = result is not None and (
                result.exit_code == 1 and not result.timed_out
                and not (result.stdout_bytes or result.stderr_bytes or truncated)
                and not any(output.values()) and not redacted_values and operation != "administrator.run"
                and _standalone_search(command, inspection)
            )
            search_outcome = {"noMatches": True} if no_matches else {}
            if job:
                job.set_output({**safe_output, "truncated": truncated, **search_outcome})
            for channel, text in safe_output.items():
                if delta := text[len(published_output[channel]):]:
                    await emit(channel, delta)
    failed = result.exit_code != 0 and not no_matches
    if job:
        await job.finish("timed_out" if result.timed_out else "failed" if failed else "completed", result.exit_code)
    error = "process.timedOut" if result.timed_out else "process.commandFailed" if failed else None
    metadata = {"shellExecution": {"id": execution.id, "startedAt": execution.started_at.isoformat()}, **search_outcome}
    if error:
        metadata["errorCode"] = error
    tool_result = ToolResult.json(
        {
            **result.model_dump(by_alias=True),
            **search_outcome,
            "requestedArguments": requested_arguments,
            "executedArguments": executed_arguments,
            "userEdited": requested_arguments != executed_arguments,
            "output": {**safe_output, "truncated": truncated},
            **(error_payload(error) if error else {}),
        },
        metadata=metadata,
    )
    tool_result.is_error = error is not None
    return tool_result


def _pending_shell_result(
    job_id: str, status: str, source: BackgroundSource | None, *, metadata: dict | None = None,
) -> ToolResult:
    transition = {
        "user": "The user moved the running command to the background.",
        "auto": "The host moved the command to the background after the foreground wait time.",
        "agent": "You started the command in the background.",
    }.get(source, "The command is running in the background.")
    return ToolResult.json({
        "jobId": job_id, "status": status, "backgroundSource": source,
        "message": f"{transition} The same process is still running. No final output or exit status is available. "
                   "Continue independent work. Wait for the host's final result before taking any step that depends on it. "
                   "Do not predict the result, poll for completion, or repeat the command. "
                   "If only waiting remains and end_turn is available, call it without a status message. "
                   "The host will resume you when the result arrives.",
    }, metadata=metadata)


async def _run_process(
    context: ToolContext, operation: str, arguments: dict[str, Any], *,
    requested_arguments: dict[str, Any], executed_arguments: dict[str, Any],
    redacted_values: tuple[str, ...] = (), inspection: ShellInspectResult | None = None,
    background: bool = False,
) -> ToolResult:
    from mato_loop_backend.settings.models import UserPreferences
    from mato_loop_backend.settings.store import SettingsStore

    eligible = operation == INTERACTIVE_SHELL_RUN_OPERATION
    if background and not eligible:
        return ToolResult.error("process.backgroundUnavailable")
    preferences = await SettingsStore.load(context.db, UserPreferences, user_id=context.session.user_id) if eligible else None
    await context.db.commit()
    job_id = uuid4()
    execution = ShellOutput(str(job_id), datetime.now(UTC))
    options = dict(requested_arguments=requested_arguments, executed_arguments=executed_arguments,
                   redacted_values=redacted_values, inspection=inspection, execution=execution)
    if not eligible:
        return await _capture_process(context, operation, arguments, **options)

    client = files_access.workspace_client(context)
    environment = arguments.get("environment")
    # A saved variable can change under the same reference. Keep only a process-local tag for matching.
    env_tag = b""
    if environment:
        binding = json.dumps([executed_arguments.get("environment"), environment], sort_keys=True).encode()
        env_tag = hmac.digest(_JOB_ENV_KEY, binding, "sha256")
    command_key = (arguments["currentDirectory"], arguments["command"], env_tag)
    if existing := matching_background_job(context.session.id, context.run_id, client.agent_id, command_key):
        return _pending_shell_result(str(existing.row.id), existing.row.status, existing.background_source)
    command = redact_process_output({"command": arguments["command"]}, redacted_values)["command"].replace("\x00", "")
    job = LiveShellJob(ShellJob(
        id=job_id, session_id=context.session.id, run_id=context.run_id, tool_call_id=context.tool_call.id,
        execution_agent_id=client.agent_id, command=command, status="running", started_at=execution.started_at,
        output={"stdout": "", "stderr": ""},
    ), context.session.user_id, command_key=command_key)

    async def execute() -> ToolResult:
        try:
            return await _capture_process(context, operation, arguments, job=job, **options)
        except asyncio.CancelledError:
            await job.finish("unknown")
            raise
        except ExecutionClientError as exc:
            status = "cancelled" if exc.code == "process.interrupted" else (
                "unknown" if exc.code.endswith("outcomeUnknown") else "failed"
            )
            await job.finish(status)
            raise
        except Exception:
            await job.finish("unknown")
            raise

    task = asyncio.create_task(execute())
    register(job, task)
    ready = asyncio.create_task(job.ready.wait())
    detached = asyncio.create_task(job.detached.wait())
    try:
        await asyncio.wait((task, ready), return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result()
        job.publish()
        if not background:
            delay = preferences.shell_background_after_seconds if preferences and preferences.shell_auto_background else None
            timeout = arguments.get("timeoutSeconds")
            if timeout is not None and delay is not None and timeout <= delay:
                delay = None
            done, _ = await asyncio.wait((task, detached), timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            if task in done and not job.detached.is_set():
                return task.result()
        if not job.detached.is_set():
            await job.background("agent" if background else "auto")
        if not job.detached.is_set():
            return await task
        return _pending_shell_result(execution.id, "running", job.background_source, metadata={
            "shellExecution": {"id": execution.id, "startedAt": execution.started_at.isoformat(),
                               "currentDirectory": command_key[0]},
        })
    except asyncio.CancelledError:
        if job.detached.is_set():
            await job.stop(suppress_wakeup=True)
        else:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise
    except Exception:
        if not job.detached.is_set() and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise
    finally:
        ready.cancel()
        detached.cancel()


async def _authorize_shell(context: ToolContext, requests, reference=None) -> bool:
    edited_approval = context.approval_resolution.get("argument_edit_approved")
    try:
        if len(requests) > 1:
            for request in requests:
                if await context.ask_handler(request, check_only=True) in {PermissionDecision.DENY, PermissionDecision.USER_DENIED}:
                    return False
        # Approve writing before reading so its included read right avoids a redundant prompt.
        for request in sorted(requests, key=lambda item: item.capability == "shell.read"):
            # The user's edit consent covers the whole revalidated command, not only its first category.
            if edited_approval is not None:
                context.approval_resolution["argument_edit_approved"] = edited_approval
            allowed = (
                await administrator.authorize(context, request, reference)
                if request.resource_type == "execution_administrator"
                else await tools_access.allow(context, request)
            )
            if not allowed:
                return False
        if len(requests) > 1:
            for request in requests:
                if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
                    return False
        return True
    finally:
        if edited_approval is not None:
            context.approval_resolution.pop("argument_edit_approved", None)


async def _shell_run(arguments: ShellRunArguments, context: ToolContext) -> ToolResult:
    if arguments.background and (not context.shell_background_allowed or arguments.elevated):
        return ToolResult.error("process.backgroundUnavailable")
    client = files_access.workspace_client(context)
    if client.current_directory is None:
        return ToolResult.error("permission.denied", params={"reason": "working_directory_required"})
    if arguments.elevated:
        if not client.supports("administrator.run") or not client.supports("shell.classify"):
            return ToolResult.error("executionAgent.operationUnavailable")
        shell_arguments = {"command": arguments.command, "currentDirectory": client.current_directory}
        await context.db.commit()
        inspection = await client.request("shell.classify", shell_arguments, ShellInspectResult)
        permissions = tuple(administrator_permission(
            client.agent_id, client.current_directory, capability=f"shell.{category}",
            command=arguments.command, inspection=inspection,
            environment=arguments.model_dump(mode="json").get("environment"),
        ) for category in inspection.required_categories)
        if not await _authorize_shell(context, permissions, arguments.sudo_password_ref):
            return ToolResult.error("permission.denied")
        inspection = await administrator.invoke(context, "shell.inspect", shell_arguments, ShellInspectResult, arguments.sudo_password_ref)
        if isinstance(inspection, ToolResult):
            return inspection
        if arguments.environment:
            inspection = inspection.model_copy(update={"analysis_complete": False})
        permissions = tuple(administrator_permission(
            client.agent_id, client.current_directory, capability=f"shell.{category}",
            command=arguments.command, inspection=inspection,
            environment=arguments.model_dump(mode="json").get("environment"),
        ) for category in inspection.required_categories)
        if not await _authorize_shell(context, permissions, arguments.sudo_password_ref):
            return ToolResult.error("permission.denied")
        resolved = await resolve_secret_refs(context, arguments.environment)
        if isinstance(resolved, ToolResult):
            return resolved
        reference = await effective_sudo_reference(
            context.db, context.session, context.run_secret_refs, client.agent_id, arguments.sudo_password_ref,
        )
        requested = arguments.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        payload = await administrator.request_arguments(context, "shell.run", {
            **shell_arguments, "expectedInspectionRevision": inspection.inspection_revision,
            **({"timeoutSeconds": arguments.timeout} if arguments.timeout is not None else {}),
            **({"environment": resolved} if resolved else {}),
        }, reference)
        if isinstance(payload, ToolResult):
            return payload
        password = payload.get("sudoPassword")
        try:
            return await _run_process(
                context, "administrator.run", payload,
                requested_arguments=requested, executed_arguments=requested,
                redacted_values=(*resolved.values(), *((password,) if password else ())),
                inspection=inspection,
            )
        except ExecutionClientError as exc:
            if exc.code in {"process.sudoAuthFailed", "process.sudoAuthRequired"}:
                discard_sudo_reference(context, reference)
            raise
    operation = INTERACTIVE_SHELL_RUN_OPERATION if context.shell_background_allowed else "shell.run"
    if context.shell_background_allowed and not client.supports(operation):
        return ToolResult.error("executionAgent.updateRequired")
    requested = arguments.model_dump(
        mode="json", exclude_none=True, exclude_defaults=True
    )
    executed = requested
    await context.db.commit()
    inspection = await client.request(
        "shell.inspect",
        {"command": executed["command"], "currentDirectory": client.current_directory},
        ShellInspectResult,
    )
    assert isinstance(inspection, ShellInspectResult)
    if arguments.environment:
        inspection = inspection.model_copy(update={"analysis_complete": False})
    permissions = shell_command_permissions(
        client.agent_id, client.current_directory, executed["command"], inspection,
        environment=arguments.model_dump(mode="json").get("environment"),
    )
    if not await _authorize_shell(context, permissions):
        return ToolResult.error("permission.denied")
    resolved = await resolve_secret_refs(context, arguments.environment)
    if isinstance(resolved, ToolResult):
        return resolved
    environment = resolved
    process_arguments = {
        "command": executed["command"],
        "currentDirectory": client.current_directory,
        "timeoutSeconds": arguments.timeout,
        "expectedInspectionRevision": inspection.inspection_revision,
        **({"environment": environment} if environment else {}),
    }
    info = execution_agent_connections.system_info(client.agent_id)
    if info is not None and info.temporary_directory is not None and info.session_temporary_directory_supported:
        from mato_loop_backend.sessions.service import execution_filesystem_policy

        settings = await tools_access.profile_tool_settings(context)
        if settings._temporary_files_enabled:
            agent = await context.db.get(ExecutionAgent, client.agent_id)
            if agent is not None and execution_filesystem_policy(agent, info.temporary_directory) != "deny":
                process_arguments["temporarySessionId"] = str(context.session.id)
    request = RequestMessage(
        id=uuid4(), operation=operation, arguments=process_arguments
    )
    if len(request.model_dump_json(by_alias=True).encode()) > MAX_REQUEST_BYTES:
        return ToolResult.error("executionAgent.requestTooLarge")
    return await _run_process(
        context,
        operation,
        process_arguments,
        requested_arguments=requested,
        executed_arguments=executed,
        redacted_values=tuple(environment.values()),
        inspection=inspection,
        background=arguments.background,
    )


LIST_EXECUTION_AGENTS = ToolDefinition(
            "list_execution_agents",
            "List computers, session selection and enabled profile-visible integrations. Configuration only, not readiness or permission.",
            ListExecutionAgentsArguments, _list_execution_agents,
            group="agent", label="Computer anzeigen", icon="computer",
            actions=(_EXECUTION_AGENTS_LIST,),
            discovery_hint="Find a computer ID.",
        )

SELECT_EXECUTION_AGENT = ToolDefinition(
            "select_execution_agent",
            "Select one listed connected MatoLoop Agent for this session before using paths on another computer. "
            "Call alone. Configured policies and grants determine approval. After success, use the tools and "
            "directory of the selected agent. Switching does not move an assigned Git worktree. If no directory "
            "is selected and the task needs one, ask the user or use change_directory with a known path. "
            "Previous results keep their computer binding.",
            SelectExecutionAgentArguments, _select_execution_agent,
            group="agent", label="Computer übernehmen", icon="computer",
            actions=(_EXECUTION_AGENT_SELECT,),
            discovery_hint="Select a computer if none is selected or the task needs another computer.",
        )

GET_SYSTEM_INFO = ToolDefinition(
            "get_system_info",
            "Use the selected computer context first. Call this tool only for additional system details, "
            "such as CPU model or free disk space. No working directory required.",
            SystemInfoArguments,
            _get_system_info,
            tool_type="computer",
            required_operation="system.info",
            group="process",
            label="Systeminformationen",
            icon="computer",
            actions=(_SYSTEM_INFO,),
        )

CHANGE_DIRECTORY = ToolDefinition(
            "change_directory",
            "Resolve a directory on the selected computer and make it the persistent current directory. "
            "File and shell tools already use the current directory; call this only to select a different directory. "
            "Use this instead of shell cd; shell cd applies only to that shell call.",
            ChangeDirectoryArguments,
            _change_directory,
            tool_type="computer",
            required_operation="filesystem.resolve",
            group="process",
            label="Verzeichnis wechseln",
            icon="drive_file_move",
            requires_permission_reason=True,
        )

SHELL_RUN = ToolDefinition(
            "shell_run",
             "Run in a fresh shell in currentDirectory. State and cd do not persist; use change_directory. "
             "Use PowerShell-compatible syntax on Windows and POSIX-compatible syntax on POSIX Agents; "
             "do not submit bash commands to a Windows Agent or assume Git Bash/Linux utilities. "
             "For long commands, stream progress and errors without delaying filters. Use native progress bars "
             "when supported without a terminal, otherwise real milestones, not estimated percentages. "
             "Preflight checks read/write/delete permissions. This is not an OS sandbox. Read means no recognized "
             "mutation; side effects remain possible. Incomplete analysis is separate. Normal consent binds computer and category. "
             "Users may edit commands; results identify edits. Without timeout, ordinary chat commands "
             "have no default time limit, even with environment references. Other commands keep their default. "
             "Nonzero exits/timeouts return errors with bounded output unless noMatches=true (search exit 1). "
             "In chat use background=true on request or for long commands to allow parallel work or keep chat free. "
             "Keep short blocking commands in the foreground. Users or preferences may background a pending command. "
             "A job ID is not success. Until the host delivers results, work independently; never poll or rerun. "
             "elevated=true runs as administrator with the same category checks. Use environment references; "
             "sudo preserves only explicitly named variables. Omit sudo_password_ref to reuse authentication "
             "or request missing administrator input directly. Pass an existing matching reference explicitly; "
             "use secret_input with administrator=true for advance or grouped input. "
             "Passwords authenticate only. Elevated/explicit-environment consent binds exact command/context. "
             "Never put sudo, password pipes, or passwords in the command.",
            ShellRunArguments,
            _shell_run,
            tool_type="computer",
            required_operation="shell.run",
            group="process",
            label="Shell-Befehl ausführen",
            icon="terminal",
             actions=(_SHELL_READ, _SHELL_WRITE, _SHELL_DELETE),
             alternative_action_groups=(frozenset({"shell.read", "shell.write", "shell.delete"}),),
            permission_reason_instruction=(
                "Explain the command's purpose and relevant effects in plain language. Keep it short and do not merely repeat the command."
            ),
            approval_edit_fields=(
                ApprovalEditField(("command",), "Befehl", "textarea", True, 256 * 1024),
            ),
        )

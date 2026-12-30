from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import select

import mato_loop_backend.permissions.resolution as permissions_resolution
import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.agent.session_secrets import session_secrets
from mato_loop_backend.agent.session_settings import apply_run_session_settings
from mato_loop_backend.agent.subagents import parent_run_for_child, permission_origin
from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import AgentRun, ExecutionAgent
from mato_loop_backend.notifications import (
    NotificationDraft,
    NotificationService,
    run_notification_mode,
)
from mato_loop_backend.personal_variables import (
    get_personal_variable,
    get_personal_variable_by_name,
    list_personal_variables,
    personal_variable_payload,
)
from mato_loop_backend.settings import ToolExecutionPolicy
from mato_loop_backend.tools.actions import _SECRETS_ACCESS, _SECRETS_WRITE
from mato_loop_backend.tools.arguments import (
    AdministratorQuestionTarget,
    NotifyArguments,
    ProtectedQuestionArguments,
    ProtectedQuestionItem,
    ProtectedQuestionResolution,
    QuestionArguments,
    SecretInputArguments,
    TaskArguments,
    TaskStopArguments,
    TodoWriteArguments,
    ToolArguments,
    VariableReadArguments,
    VariableWriteArguments,
)
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition as ToolDefinition
from mato_loop_backend.tools.contracts import ToolResult as ToolResult
from mato_loop_backend.tools.secrets import allow_personal_variables, effective_sudo_reference

SECRET_INPUT_USAGE = (
    "Continue the requested work in this run where the available inputs are sufficient; "
    "do not finish with an acknowledgement. "
    "Inputs listed in unanswered were skipped by the user; do not assume their values or "
    "repeat those questions unless requested. Explain work blocked by missing inputs. "
    "Copy references exactly. run-secret references are reusable until this run ends; "
    "a final answer ends the run. session-secret references last until removed or the backend restarts."
)


async def _question(arguments: QuestionArguments, context: ToolContext) -> ToolResult:
    answers = await context.ask_user(arguments)
    if answers is None:
        return ToolResult.error("question.expired")
    if answers == "rejected":
        return ToolResult.error("question.rejected")
    return ToolResult.json(
        {
            "answers": [
                {
                    "questionId": question.id,
                    "question": question.question,
                    "answers": answers[question.id],
                    "answered": bool(answers[question.id]),
                }
                for question in arguments.questions
            ]
        }
    )


async def _variable_read(
    arguments: VariableReadArguments, context: ToolContext
) -> ToolResult:
    if not (await group_access(context.db, context.session.user_id)).allows("variables"):
        return ToolResult.error("auth.groupDenied")
    if arguments.name is not None:
        variable = await get_personal_variable_by_name(
            context.db, context.session.user_id, arguments.name
        )
        if variable is None:
            return ToolResult.error("personalVariable.notFound")
        variables = [variable]
    else:
        variables = await list_personal_variables(context.db, context.session.user_id)
        if arguments.prefix is not None:
            base = arguments.prefix.lower()
            variables = [
                variable for variable in variables
                if variable.metadata_json.get("secret") is True
                and (variable.label.lower() == base or variable.label.lower().startswith(f"{base}_"))
            ]
        elif arguments.query is not None:
            query = arguments.query.casefold()
            variables = [
                variable for variable in variables
                if query in variable.label.casefold()
                or (isinstance(description := variable.metadata_json.get("description"), str)
                    and query in description.casefold())
            ]
            if not variables:
                return ToolResult.json({"variables": []})
    if not await allow_personal_variables(context, variables):
        return ToolResult.error("permission.denied")
    return ToolResult.json(
        {
            "variables": [
                {
                    **personal_variable_payload(variable),
                    "valueRef": str(variable.id),
                }
                for variable in variables
            ]
        }
    )


async def collect_secret_input(
    arguments: SecretInputArguments, context: ToolContext
) -> ToolResult:
    # Reuse run-local answers across direct-message continuations without extending their lifetime.
    known = {
        **{name: ref for name, ref in context.run_secret_refs.items()
           if context.one_time_secrets.get(UUID(ref.removeprefix("run-secret:"))) is not None},
        **session_secrets.references(context.session.id),
    }
    administrator = None
    administrator_input = next((item for item in arguments.inputs if item.administrator), None)
    if administrator_input is not None:
        client = context.execution_client
        if client is None or client.agent_id != context.session.preferred_execution_agent_id:
            return ToolResult.error("permission.denied")
        agent = await context.db.scalar(select(ExecutionAgent).where(
            ExecutionAgent.id == client.agent_id,
            ExecutionAgent.user_id == context.session.user_id,
            ExecutionAgent.revoked_at.is_(None),
        ))
        if agent is None:
            return ToolResult.error("permission.denied")
        administrator = AdministratorQuestionTarget(agent_id=agent.id, alias=agent.display_name)
        if not administrator_input.refresh:
            reference = await effective_sudo_reference(
                context.db, context.session, context.run_secret_refs, agent.id,
                known.get(administrator_input.name),
            )
            if reference is not None:
                known[administrator_input.name] = str(reference)
    missing = [item for item in arguments.inputs if item.refresh or item.name not in known]
    if not missing:
        return ToolResult.json({
            "environment": {item.name: known[item.name] for item in arguments.inputs},
            "unanswered": [],
            "instruction": SECRET_INPUT_USAGE,
        })
    allow_save = permissions_resolution.tool_execution_policy(
        context.tool_settings, _SECRETS_WRITE.capability
    ) != ToolExecutionPolicy.DISABLED and (await group_access(context.db, context.session.user_id)).allows("variables")
    answers = await context.ask_user(
        ProtectedQuestionArguments(
            questions=[
                ProtectedQuestionItem(
                    id=item.name,
                    header=item.label,
                    question=item.question,
                    type="password" if item.masked else "value",
                    one_time=True,
                    allow_personal_variable_save=allow_save and not item.administrator,
                    administrator=administrator if item.administrator else None,
                )
                for item in missing
            ]
        )
    )
    if answers is None:
        return ToolResult.error("question.expired")
    if answers == "rejected":
        return ToolResult.error("question.rejected")
    assert isinstance(answers, ProtectedQuestionResolution)
    provided = [item for item in missing if answers.answers[item.name]]
    if administrator is not None and any(item.administrator for item in provided):
        await context.db.refresh(context.session)
        run = await context.db.get(AgentRun, context.run_id)
        if run is None:
            return ToolResult.error("permission.denied")
        apply_run_session_settings(context.session, run)
        if context.session.preferred_execution_agent_id != administrator.agent_id:
            return ToolResult.error("permission.denied")
    for item in missing:
        if item.refresh:
            reference = known.pop(item.name, None)
            if reference is not None:
                session_secrets.discard(context.session.id, item.name, reference)
            run_reference = context.run_secret_refs.pop(item.name, None)
            if run_reference is not None:
                context.one_time_secrets.pop(UUID(run_reference.removeprefix("run-secret:")), None)
    remembered = {
        item.name: answers.answers[item.name][0]
        for item in provided
        if item.name in answers.remember_for_session
    }
    session_environment = session_secrets.put(
        context.session.id,
        remembered,
        {
            item.name: item.description or f"Administrator password for {administrator.alias}"
            for item in provided
            if (item.description or item.administrator) and item.name in answers.remember_for_session
        },
    )
    environment = {item.name: known[item.name] for item in arguments.inputs if item.name in known}
    for item in provided:
        if item.name in session_environment:
            environment[item.name] = session_environment[item.name]
        else:
            secret_id = uuid4()
            context.one_time_secrets[secret_id] = answers.answers[item.name][0]
            environment[item.name] = f"run-secret:{secret_id}"
            context.run_secret_refs[item.name] = environment[item.name]
    return ToolResult.json({
        "environment": environment,
        "unanswered": [item.name for item in missing if not answers.answers[item.name]],
        "instruction": SECRET_INPUT_USAGE,
    })


async def _variable_write(
    arguments: VariableWriteArguments, context: ToolContext
) -> ToolResult:
    if not (await group_access(context.db, context.session.user_id)).allows("variables"):
        return ToolResult.error("auth.groupDenied")
    context.tool_settings = await tools_access.profile_tool_settings(context)
    if permissions_resolution.tool_execution_policy(
        context.tool_settings, "secrets.write", ToolExecutionPolicy.ASK
    ) == ToolExecutionPolicy.DISABLED or not context.tool_settings.tool_availability.get(
        "variable_write", True
    ):
        return ToolResult.error("tool.unavailable")
    action = "update" if arguments.variable_id is not None else "create"
    if arguments.variable_id is not None:
        variable = await get_personal_variable(
            context.db, context.session.user_id, arguments.variable_id
        )
        if variable is None:
            return ToolResult.error("personalVariable.notFound")
    questions = ProtectedQuestionArguments(
        questions=[
            ProtectedQuestionItem(
                id="value",
                header="Secret" if arguments.secret else "Variable",
                question=f"Welcher Wert soll als {arguments.name} gespeichert werden?",
                type="password" if arguments.secret else "value",
                save_proposal={
                    "name": arguments.name,
                    "description": arguments.description,
                    "secret": arguments.secret,
                    "action": action,
                    "variable_id": arguments.variable_id,
                    "agent_profile_id": context.agent_profile_id,
                    "trust_level": context.model_trust_level,
                },
            )
        ]
    )
    answers = await context.ask_user(questions)
    if answers is None:
        return ToolResult.error("question.expired")
    if answers == "rejected":
        return ToolResult.error("question.rejected")
    if not answers["value"]:
        return ToolResult.json({"saved": False, "name": arguments.name, "unanswered": ["value"]})
    if not (await group_access(context.db, context.session.user_id)).allows("variables"):
        return ToolResult.error("auth.groupDenied")
    saved = await get_personal_variable_by_name(
        context.db, context.session.user_id, arguments.name
    )
    if saved is None:
        return ToolResult.error("personalVariable.notFound")
    return ToolResult.json(
        {
            "saved": True,
            "name": arguments.name,
            "description": arguments.description,
            "secret": arguments.secret,
            "valueRef": str(saved.id),
        }
    )


async def _task(arguments: TaskArguments | TaskStopArguments, context: ToolContext) -> ToolResult:
    if context.task_handler is None:
        return ToolResult.unavailable("delegation_unavailable")
    return await context.task_handler(arguments)


async def _todo_write(arguments: TodoWriteArguments, _context: ToolContext) -> ToolResult:
    return ToolResult.json(arguments.model_dump(mode="json"))


async def _notify(arguments: NotifyArguments, context: ToolContext) -> ToolResult:
    session = await permission_origin(context.db, context.session)
    origin_id = parent_run_for_child(context.run_id) or context.run_id
    if await context.db.scalar(run_notification_mode(origin_id, session.id)) == "errors_only":
        return ToolResult.json({"created": False, "updated": False, "suppressedBy": "errors_only"})
    notification_id, created = await NotificationService.upsert_agent_notice(context.db, NotificationDraft(
        user_id=session.user_id, session_id=session.id, kind="agent.notice",
        title=arguments.title, body=arguments.body, priority=arguments.priority,
        deduplication_key=f"tool:{context.run_id}",
    ), run_id=context.run_id)
    await context.db.commit()
    if notification_id is not None:
        await NotificationService.deliver_after_commit(notification_id, silent=not created)
    return ToolResult.json(
        {"notificationId": str(notification_id), "created": created, "updated": not created}
        if notification_id is not None else {"created": False, "updated": False, "dismissed": True},
        metadata={"suppressResponseNotification": True},
    )


async def _silence(_arguments: ToolArguments, context: ToolContext) -> ToolResult:
    if await context.db.scalar(run_notification_mode(context.run_id, context.session.id)) == "always":
        return ToolResult.json({"silenced": False, "notificationMode": "always"})
    return ToolResult.json(
        {"silenced": True}, metadata={"suppressResponseNotification": True},
    )


NOTIFY = ToolDefinition(
    "notify",
    "Create or correct one persistent notification per run for the current user, linked to this session. "
    "Further calls replace its title, body, and priority without a new alert. "
    "Use for requested alerts or important findings, including during automations. "
    "A successful call replaces this run's automatic completion notification. errors_only blocks notices. "
    "Use a short plain-text title and body in the user's language, without priority symbols or labels. "
    "Priority: normal by default, warning for attention, urgent only for time-critical consequences. "
    "The host adds priority symbols; delivery and quiet-time rules stay unchanged.",
    NotifyArguments, _notify, group="agent", label="Benachrichtigung erstellen oder korrigieren", icon="notifications",
)


SILENCE = ToolDefinition(
    "silence",
    "Suppress this run's completion notification and unread indicators. Keep its final response in the session. "
    "Use for automation checks with no reportable change, or when the user asks for a quiet response. "
    "Do not silence normal chat merely because the response is short. "
    "An automation set to always cannot be silenced. Errors, approvals, questions, and explicit notices are unaffected.",
    ToolArguments, _silence, group="agent", label="Abschluss ohne Benachrichtigung", icon="notifications_off",
)


async def _end_turn(_arguments: ToolArguments, _context: ToolContext) -> ToolResult:
    return ToolResult.json({"ended": True})


END_TURN = ToolDefinition(
    "end_turn",
    "End this run without a final chat message. Call alone without text when only a background shell result remains. "
    "Do not use it to skip a result, blocker, or question the user needs now.",
    ToolArguments, _end_turn, label="Ohne Antwort beenden",
)


QUESTION = ToolDefinition(
            "question",
            "Ask 1-5 questions; call alone. Copy every requested type exactly. Examples are not "
            "options. allow_custom replaces Other; default_answers are fallbacks. "
            "Never use for commands, output, or permissions.",
            QuestionArguments,
            _question,
            group="agent",
            label="Rückfrage stellen",
            icon="help_outline",
        )

TASK = ToolDefinition(
            "task",
            "Start one subagent with description and prompt. Continue or correct with session_id and prompt. "
            "Use parallel calls for independent work. No recursion. "
            "Relay answers to pendingQuestions; resume paused children or use task_stop. "
            "Results arrive automatically. Continue independent work or reply without tools. Do not poll or restart.",
            TaskArguments,
            _task,
            group="agent",
            label="Subagent starten oder fortsetzen",
            icon="account_tree",
        )

TASK_STOP = ToolDefinition(
    "task_stop",
    "Stop one active direct subagent of this run by session_id. This does not undo completed actions.",
    TaskStopArguments, _task, group="agent", label="Subagent stoppen", icon="stop_circle",
)

TODO_WRITE = ToolDefinition(
            "todo_write",
            "Replace the current session checklist with the complete updated list. Each item has content "
            "and status: pending, in_progress, completed, or cancelled. Omitted items are removed. An "
            "empty list clears the checklist. Use at most one in_progress item. This updates tracking "
            "only; it does not perform or verify the listed work.",
            TodoWriteArguments,
            _todo_write,
            group="agent",
            label="Aufgaben aktualisieren",
            icon="checklist",
            output_preview=False,
        )

VARIABLE_READ = ToolDefinition(
            "variable_read",
            "Read a personal variable by exact name, search names and descriptions with query, or find secrets by "
            "base name with prefix. Use a filter for credential lookup; never list all secrets to resolve a missing match. "
            "Check descriptions for account, scope, and purpose even for a single match. For services with multiple "
            "instances, require an exact match to the independently verified base URL. Ask which saved entry to use "
            "if unclear; do not guess or try other secrets. Secret values are never returned; use valueRef "
            "with shell_run.environment to provide a value directly to an isolated process.",
            VariableReadArguments,
            _variable_read,
            group="agent",
            label="Variable lesen",
            icon="key",
            actions=(_SECRETS_ACCESS,),
            releases_private_data=True,
        )

VARIABLE_WRITE = ToolDefinition(
            "variable_write",
            "Ask for and durably save one personal variable or secret only when the user explicitly requests "
            "storage; otherwise use secret_input. Never put the value in tool arguments. Include variable_id "
            "only when updating an exact existing variable. Add description when its purpose is known.",
            VariableWriteArguments,
            _variable_write,
            group="agent",
            label="Variable speichern",
            icon="password",
            actions=(_SECRETS_WRITE,),
        )

SECRET_INPUT = ToolDefinition(
            "secret_input",
            "Call alone to collect credentials and continue using references, never values. Reuse live refs. "
            "After rejection, set refresh=true with the same field names; submission replaces old refs even for skipped fields, "
            "cancellation preserves them. Refs last for this run unless remembered for the session. "
            "Pass refs to protected text, shell_run.environment or customize_matoloop; persist only on explicit request. "
            "Admin input: administrator=true, masked=true, then sudo_password_ref. Elevated tools can request it directly.",
            SecretInputArguments,
            collect_secret_input,
            output_preview=False,
            group="agent",
            label="Secret einmalig abfragen",
            icon="password",
        )

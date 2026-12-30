from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.automations import (
    AutomationError,
    AutomationService,
    automation_access_clause,
    automation_definition,
    automation_next_run_at,
    runtime_snapshot,
)
from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import Automation, ChatSession
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionDisplayItem,
    PermissionRequest,
    automation_collection_scope,
    automation_scope,
    session_browse_permission,
)
from mato_loop_backend.sessions.archive import active_session_clause, is_session_archived
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.actions import (
    _AUTOMATION_CREATE,
    _AUTOMATION_DELETE,
    _AUTOMATION_READ,
    _AUTOMATION_RUN,
    _AUTOMATION_UPDATE,
)
from mato_loop_backend.tools.arguments import (
    CreateAutomationArguments,
    DeleteAutomationArguments,
    EditAutomationArguments,
    GetAutomationArguments,
    ListAutomationsArguments,
    RunAutomationArguments,
)
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition as ToolDefinition
from mato_loop_backend.tools.contracts import ToolResult as ToolResult
from mato_loop_backend.tools.session_handoff import require_management_run
from mato_loop_backend.tools.sessions import session_read_permission


async def _allow_work(context: ToolContext, request: PermissionRequest, session_id: UUID, model_id: UUID | None) -> bool:
    from mato_loop_backend.sessions.service import SessionServiceError

    try:
        run = await require_management_run(context)
    except SessionServiceError:
        return False
    # A saved job follows the execution session's *future* permissions. A
    # different session or model is not covered by this run's authority.
    other = (session_id != context.session.id or run.agent_profile_id != context.session.agent_profile_id
             or (model_id is not None and model_id != run.model_config_id))
    return await tools_access.allow(context, replace(
        request, available_decisions=("allow_once", "deny"),
        approval_details={**(request.approval_details or {}), "destinationApproval": other,
                          "executionSessionId": str(session_id), "modelId": str(model_id) if model_id else None},
        display_items=request.display_items + ((
            PermissionDisplayItem("Ausführung mit eigenen Rechten", f"/chat?session={session_id}"),
            PermissionDisplayItem("Modell für Agentenläufe", str(model_id) if model_id else "Jeweiliges Sessionmodell"),
        ) if other else ()),
    ))


def _automation_collection_permission(
    context: ToolContext,
    capability: str,
    *,
    action_kind: str,
    title: str,
    summary: str,
    display_items: tuple[PermissionDisplayItem, ...] = (),
    approval_details: dict[str, Any] | None = None,
    current_session_only: bool = False,
) -> PermissionRequest:
    return PermissionRequest(
        capability=capability,
        resource_type="session_automation_collection" if current_session_only else "automation_collection",
        resource_scope=automation_collection_scope(
            context.session.user_id, context.session.id
        ),
        action_kind=action_kind,
        risk_level="medium",
        title=title,
        summary=summary,
        resource_display="Eigene Automationen",
        display_items=display_items,
        approval_details=approval_details,
    )


def _automation_permission(
    context: ToolContext,
    automation: Automation,
    capability: str,
    *,
    action_kind: str,
    title: str,
    summary: str,
    risk_level: str = "medium",
    display_items: tuple[PermissionDisplayItem, ...] = (),
    approval_details: dict[str, Any] | None = None,
) -> PermissionRequest:
    return PermissionRequest(
        capability=capability,
        resource_type="automation",
        resource_scope=automation_scope(
            automation.id,
            automation.revision,
            context.session.user_id,
            context.session.id,
        ),
        action_kind=action_kind,
        risk_level=risk_level,
        title=title,
        summary=summary,
        resource_display=f"{automation.name} (Revision {automation.revision})",
        display_items=display_items,
        approval_details=approval_details,
    )


def _definition_fields(arguments: CreateAutomationArguments | EditAutomationArguments) -> dict[str, Any]:
    return {
        "name": arguments.name, "task": arguments.task, "enabled": arguments.enabled,
        "action": arguments.run_action, "overlap": arguments.overlap,
        "model_id": arguments.model_id if arguments.run_action == "agent" else None,
        "notification_mode": arguments.notification_mode,
        "schedules": [item.model_dump(exclude_none=True) for item in arguments.schedules],
    }


def _automation_schedule_json(schedules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in item.items()
        }
        for item in schedules
    ]


def _automation_schedule_lines(schedules: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(
        f'{item.get("run_at") or "{} | {}".format(item["cron"], item["timezone"])} | '
        f'{"aktiv" if item["enabled"] else "inaktiv"}'
        f'{" | gültig bis " + item["valid_until"] if item.get("valid_until") else ""}'
        for item in _automation_schedule_json(schedules)
    ) or ("Keine Zeitpläne",)


_ACTION_LABELS = {
    "agent": "Agent ausführen",
    "notify": "Nur benachrichtigen (bis 4.000 Zeichen, bei Webhooks ggf. Text vom Absender)",
}
_OVERLAP_LABELS = {
    "skip": "Überspringen",
    "queue": "Einzeln einreihen",
    "merge": "Wartende Ereignisse je Auslöser und Revision in begrenzten Gruppen zusammenfassen",
}
_OVERLAP_TITLE = "Bei Überschneidung automatischer Agentenläufe (auch Webhooks)"
_NOTIFICATION_LABELS = {"always": "Immer", "agent": "Agent entscheidet", "errors_only": "Nur bei Fehlern"}


def _automation_tool_error(exc: AutomationError | ApiError, context: ToolContext) -> ToolResult:
    # A stale mutation can fail before read access to that revision was checked.
    if exc.code == "automation.changed" and context.model_trust_level == TrustLevel.PUBLIC:
        return ToolResult.error(exc.code)
    return ToolResult.error(exc.code, field=exc.field, params=exc.params)


async def _list_automations(
    arguments: ListAutomationsArguments, context: ToolContext
) -> ToolResult:
    if not (await group_access(context.db, context.session.user_id)).allows("automations"):
        return ToolResult.error("auth.groupDenied")
    permission = _automation_collection_permission(
        context,
        "automation.read",
        action_kind="list_automations",
        title="Automationen anzeigen?",
        summary="Der Agent möchte die eigenen Automationen kompakt anzeigen.",
        current_session_only=arguments.scope == "session",
    )
    if not await tools_access.allow(context, permission):
        return ToolResult.error("permission.denied")
    scope = []
    if arguments.scope == "session":
        scope.append(ChatSession.id == context.session.id)
    elif context.model_trust_level == TrustLevel.PUBLIC:
        # Listing automations must not implicitly request access to all private chats.
        private = session_browse_permission(include_private=True, trust_level=context.model_trust_level)
        if await context.ask_handler(private, check_only=True) != PermissionDecision.ALLOW:
            scope.append((ChatSession.id == context.session.id) | (ChatSession.trust_level == "public"))
    rows = (await context.db.execute(
        select(Automation, ChatSession.trust_level)
        .join(ChatSession, ChatSession.id == Automation.execution_session_id)
        .options(selectinload(Automation.schedules))
        .where(Automation.user_id == context.session.user_id, ChatSession.user_id == context.session.user_id,
               active_session_clause(), automation_access_clause(), *scope)
        .order_by(Automation.updated_at.desc(), Automation.id.desc())
        .limit(arguments.limit + 1)
    )).all()
    items = rows[: arguments.limit]
    return ToolResult.json(
        {
            "automations": [
                {
                    "id": str(item.id),
                    "executionSessionId": str(item.execution_session_id),
                    "name": item.name,
                    "modelId": str(item.model_id) if item.model_id else None,
                    "enabled": item.enabled,
                    "action": item.action or "agent",
                    "overlap": item.overlap or "skip",
                    "notificationMode": item.notification_mode or "agent",
                    "revision": item.revision,
                    "scheduleCount": len(item.schedules),
                    "nextRunAt": when.isoformat() if (when := automation_next_run_at(item)) else None,
                }
                for item, _ in items
            ],
            "limit": arguments.limit,
            "hasMore": len(rows) > arguments.limit,
            "contentIsUntrusted": True,
        },
        trust_level=TrustLevel.PRIVATE if any(trust != "public" for _, trust in rows) else None,
    )


async def _get_automation(
    arguments: GetAutomationArguments, context: ToolContext
) -> ToolResult:
    try:
        automation = await AutomationService.owned(
            context.db, arguments.automation_id, context.session.user_id
        )
        expected_revision = automation.revision
        target_id = automation.execution_session_id
        permission = _automation_permission(
            context, automation, "automation.read", action_kind="get_automation",
            title="Automation anzeigen?",
            summary=f'Der Agent möchte „{automation.name}“ in Revision {expected_revision} vollständig anzeigen.',
        )
        if not await tools_access.allow(context, permission):
            return ToolResult.error("permission.denied")
        target, read = ((context.session, None) if target_id == context.session.id
                        else await session_read_permission(context, target_id))
        if target is None:
            return ToolResult.error("permission.denied")
        if read is not None and read.capability == "session.read_sensitive":
            if not await tools_access.allow(context, replace(
                read, title="Private Automation anzeigen?", available_decisions=("allow_once", "deny"),
                summary="Der Agent möchte Aufgabe und Ausführungseinstellungen einer privaten Session lesen.",
                resource_display=permission.resource_display, approval_details={"revision": expected_revision},
            )):
                return ToolResult.error("permission.denied")
            # The sensitive approval may have waited. Reload both access and source data.
            if await context.ask_handler(permission, check_only=True) != PermissionDecision.ALLOW:
                return ToolResult.error("permission.denied")
            target, _ = await session_read_permission(context, target_id)
            if target is None:
                return ToolResult.error("permission.denied")
        automation = await AutomationService.owned(
            context.db, arguments.automation_id, context.session.user_id
        )
        if automation.execution_session_id != target_id:
            return ToolResult.error("permission.denied")
        if automation.revision != expected_revision:
            raise AutomationError(
                "automation.changed", params={"currentRevision": automation.revision}
            )
        archived = await is_session_archived(context.db, target)
        when = automation_next_run_at(automation, archived=archived)
        return ToolResult.json({
            **automation_definition(automation), "contentIsUntrusted": True,
            "nextRunAt": when.isoformat() if when else None,
            "sessionArchived": archived,
            "runtime": runtime_snapshot(target),
        }, trust_level=TrustLevel.PRIVATE if target.trust_level != "public" else None)
    except (ApiError, AutomationError) as exc:
        return _automation_tool_error(exc, context)


def _saved(automation: Automation, operation: str) -> ToolResult:
    return ToolResult.json({
        "id": str(automation.id), "name": automation.name, "revision": automation.revision,
        "enabled": automation.enabled, operation: True,
    })


async def _create_automation(
    arguments: CreateAutomationArguments, context: ToolContext
) -> ToolResult:
    if not (await group_access(context.db, context.session.user_id)).allows("automations"):
        return ToolResult.error("auth.groupDenied")
    fields = _definition_fields(arguments)
    try:
        preview = {
            "name": arguments.name,
            "task": arguments.task,
            "modelId": str(fields["model_id"]) if fields["model_id"] else None,
            "enabled": arguments.enabled,
            "action": arguments.run_action,
            "overlap": arguments.overlap,
            "notificationMode": arguments.notification_mode,
            "schedules": _automation_schedule_json(fields["schedules"]),
            "sessionId": str(context.session.id),
        }
        permission = _automation_collection_permission(
            context,
            "automation.create",
            action_kind="create_automation",
            title="Automation erstellen?",
            summary=(
                f'Der Agent möchte die Automation „{arguments.name}“ erstellen und '
                f'{"aktivieren" if arguments.enabled else "deaktiviert speichern"}.'
            ),
            display_items=(
                PermissionDisplayItem("Name", arguments.name),
                PermissionDisplayItem("Status", "Wird aktiviert." if arguments.enabled else "Wird deaktiviert gespeichert."),
                PermissionDisplayItem("Aktion für alle Auslöser", _ACTION_LABELS[arguments.run_action]),
                PermissionDisplayItem("Aufgabe", arguments.task),
                PermissionDisplayItem("Zeitpläne", _automation_schedule_lines(fields["schedules"]), "list"),
                PermissionDisplayItem("Ausführung", "Aktuelle Session"),
            ) + (() if arguments.run_action == "notify" else (
                PermissionDisplayItem(_OVERLAP_TITLE, _OVERLAP_LABELS[arguments.overlap]),
                PermissionDisplayItem("Modell", preview["modelId"] or "Aktuelles Sessionmodell"),
                PermissionDisplayItem("Benachrichtigungen", _NOTIFICATION_LABELS[arguments.notification_mode]),
            )),
            approval_details={"automationPreview": preview},
        )
        if not await _allow_work(context, permission, context.session.id, fields["model_id"]):
            return ToolResult.error("permission.denied")
        automation = await AutomationService.create(
            context.db,
            user_id=context.session.user_id,
            session_id=context.session.id,
            **fields,
        )
        await context.db.commit()
        return _saved(automation, "created")
    except (ApiError, AutomationError) as exc:
        await context.db.rollback()
        return _automation_tool_error(exc, context)


def _automation_edit_diff(automation: Automation, fields: dict[str, Any]) -> tuple[str, ...]:
    before_schedules = [
        {key: value for key, value in {
            "cron": item.cron_expression, "timezone": item.timezone,
            "run_at": item.next_run_at if item.cron_expression is None else None,
            "valid_until": item.valid_until, "enabled": item.enabled,
        }.items() if value is not None}
        for item in automation.schedules
    ]

    def schedules_text(schedules):
        return json.dumps(_automation_schedule_json(schedules)) if schedules else "Keine Zeitpläne"

    comparisons = (
        ("Name", automation.name, fields["name"]),
        ("Aufgabe", automation.task, fields["task"]),
        ("Aktion für alle Auslöser", _ACTION_LABELS[automation.action or "agent"], _ACTION_LABELS[fields["action"]]),
        (_OVERLAP_TITLE, _OVERLAP_LABELS[automation.overlap or "skip"], _OVERLAP_LABELS[fields["overlap"]]),
        ("Modell für Agentenläufe", str(automation.model_id) if automation.model_id else "Aktuelles Sessionmodell",
         str(fields["model_id"]) if fields["model_id"] else "Aktuelles Sessionmodell"),
        ("Aktiv", automation.enabled, fields["enabled"]),
        ("Benachrichtigungen bei Agentenläufen", _NOTIFICATION_LABELS[automation.notification_mode or "agent"],
         _NOTIFICATION_LABELS[fields["notification_mode"]]),
        ("Zeitpläne", schedules_text(before_schedules), schedules_text(fields["schedules"])),
    )
    changes = tuple(f"{label}: {before} -> {after}" for label, before, after in comparisons if before != after)
    return changes or ("Keine inhaltliche Änderung",)


async def _edit_automation(
    arguments: EditAutomationArguments, context: ToolContext
) -> ToolResult:
    try:
        automation = await AutomationService.owned(
            context.db, arguments.automation_id, context.session.user_id
        )
        if automation.revision != arguments.expected_revision:
            raise AutomationError(
                "automation.changed", params={"currentRevision": automation.revision}
            )
        saved = {
            "run_action": automation.action or "agent",
            "overlap": automation.overlap or "skip",
            "notification_mode": automation.notification_mode or "agent",
        }
        arguments = arguments.model_copy(update={
            key: value for key, value in saved.items() if key not in arguments.model_fields_set
        })
        fields = _definition_fields(arguments)
        changes = _automation_edit_diff(automation, fields)
        items = [PermissionDisplayItem("Änderungen", changes, "list")]
        if arguments.run_action == saved["run_action"]:
            items.append(PermissionDisplayItem("Aktion für alle Auslöser", _ACTION_LABELS[arguments.run_action]))
        if arguments.task == automation.task:
            items.append(PermissionDisplayItem("Aufgabe", arguments.task))
        if not await _allow_work(
            context,
            _automation_permission(
                context,
                automation,
                "automation.update",
                action_kind="edit_automation",
                title="Automation ändern?",
                summary=(
                    f'Der Agent möchte „{automation.name}“ in Revision '
                    f"{automation.revision} ändern."
                ),
                display_items=tuple(items),
                approval_details={
                    "automationChange": {
                        "automationId": str(automation.id),
                        "expectedRevision": automation.revision,
                        "action": arguments.run_action,
                        "overlap": arguments.overlap,
                        "changes": list(changes),
                    }
                },
            ),
            automation.execution_session_id, fields["model_id"],
        ):
            return ToolResult.error("permission.denied")
        automation = await AutomationService.owned(
            context.db,
            arguments.automation_id,
            context.session.user_id,
            for_update=True,
        )
        automation = await AutomationService.replace(
            context.db,
            automation,
            expected_revision=arguments.expected_revision,
            **fields,
        )
        await context.db.commit()
        return _saved(automation, "updated")
    except (ApiError, AutomationError) as exc:
        await context.db.rollback()
        return _automation_tool_error(exc, context)


async def _run_automation(
    arguments: RunAutomationArguments, context: ToolContext
) -> ToolResult:
    try:
        automation = await AutomationService.owned(
            context.db, arguments.automation_id, context.session.user_id
        )
        if automation.revision != arguments.expected_revision:
            raise AutomationError(
                "automation.changed", params={"currentRevision": automation.revision}
            )
        notify = automation.action == "notify"
        effect = "Benachrichtigung ohne KI senden" if notify else "Agentenlauf einreihen (bei laufender Automation abgelehnt)"
        if not await _allow_work(
            context,
            _automation_permission(
                context,
                automation,
                "automation.run",
                action_kind="run_automation",
                title="Automation jetzt starten?",
                summary=(
                    f'Der Agent möchte „{automation.name}“ in Revision '
                    f"{automation.revision} manuell starten: {effect}."
                ),
                display_items=(
                    PermissionDisplayItem("Auswirkung", effect),
                    PermissionDisplayItem("Titel" if notify else "Name", automation.name),
                    PermissionDisplayItem("Text", automation.task[:4_000]) if notify
                    else PermissionDisplayItem("Aufgabe", automation.task),
                ),
            ),
            automation.execution_session_id, automation.model_id,
        ):
            return ToolResult.error("permission.denied")
        run = await AutomationService.enqueue_manual(
            context.db,
            automation.id,
            context.session.user_id,
            expected_revision=arguments.expected_revision,
        )
        return ToolResult.json(
            {
                "automationId": str(automation.id),
                "revision": run.automation_revision,
                "runId": str(run.id),
                "status": run.status,
                "queued": run.status == "queued",
            }
        )
    except (ApiError, AutomationError) as exc:
        await context.db.rollback()
        return _automation_tool_error(exc, context)


async def _delete_automation(
    arguments: DeleteAutomationArguments, context: ToolContext
) -> ToolResult:
    try:
        automation = await AutomationService.owned(
            context.db, arguments.automation_id, context.session.user_id
        )
        if automation.revision != arguments.expected_revision:
            raise AutomationError(
                "automation.changed", params={"currentRevision": automation.revision}
            )
        if not await tools_access.allow(
            context,
            _automation_permission(
                context,
                automation,
                "automation.delete",
                action_kind="delete_automation",
                title="Automation endgültig löschen?",
                summary=(
                    f'Der Agent möchte „{automation.name}“ in Revision '
                    f"{automation.revision} samt Laufhistorie löschen."
                ),
                risk_level="high",
                display_items=(
                    PermissionDisplayItem(
                        "Auswirkung",
                        "Auftrag, Zeitpläne und Laufhistorie werden gelöscht. Die Session bleibt erhalten.",
                    ),
                ),
            ),
        ):
            return ToolResult.error("permission.denied")
        await AutomationService.delete(
            context.db,
            automation.id,
            context.session.user_id,
            expected_revision=arguments.expected_revision,
        )
        return ToolResult.json(
            {
                "id": str(arguments.automation_id),
                "revision": arguments.expected_revision,
                "deleted": True,
            }
        )
    except (ApiError, AutomationError) as exc:
        await context.db.rollback()
        return _automation_tool_error(exc, context)


LIST_AUTOMATIONS = ToolDefinition(
            "list_automations",
            "List automations in the current session. Use scope=all only for an owner-wide list across sessions.",
            ListAutomationsArguments,
            _list_automations,
            group="automations",
            label="Automationen anzeigen",
            icon="view_list",
            actions=(_AUTOMATION_READ,),
        )

GET_AUTOMATION = ToolDefinition(
            "get_automation",
            "Get by ID.",
            GetAutomationArguments,
            _get_automation,
            group="automations",
            label="Automation anzeigen",
            icon="schedule",
            actions=(_AUTOMATION_READ,),
        )

CREATE_AUTOMATION = ToolDefinition(
            "create_automation",
             "Create an automation in the current session if asked. Reuse an existing automation for the same task. Calendar event reminders use the calendar event tools. Use cron+timezone or offset run_at; valid_until is cron-only.",
            CreateAutomationArguments,
            _create_automation,
            group="automations",
            label="Automation erstellen",
            icon="add_task",
             actions=(_AUTOMATION_CREATE,),
             prompt_fragments=(
                 "Offer supported automation for later checks, continuation or recurring work, subject to "
                 "the user's preferences. State timing and scope briefly.",
                 "Agent runs use their session's environment and permission grants. "
                 "Name skills in task; load them with load_skill. Use "
                 "request_session_permissions for known required or recommended access before enabling work; "
                 "never execute a mutation just to obtain permission. Wait for the result. Correct invalid target names "
                 "or arguments. If preparation is unavailable, keep the automation disabled until question confirms "
                 "the user accepts possible approval waits during execution. Do not enable work that depends on "
                 "denied access. Archived sessions and projects do not run automations.",
             ),
        )

EDIT_AUTOMATION = ToolDefinition(
            "edit_automation",
            "Edit exact revision. Omit run_action, overlap or notification_mode to keep their saved values. "
            "Use cron+timezone or offset run_at; valid_until is cron-only.",
            EditAutomationArguments,
            _edit_automation,
            group="automations",
            label="Automation ändern",
            icon="edit_calendar",
            actions=(_AUTOMATION_UPDATE,),
        )

RUN_AUTOMATION = ToolDefinition(
            "run_automation",
            "Run the manual action of an exact revision only if latest asks. Manual agent starts fail when busy.",
            RunAutomationArguments,
            _run_automation,
            group="automations",
            label="Automation starten",
            icon="play_arrow",
            actions=(_AUTOMATION_RUN,),
        )

DELETE_AUTOMATION = ToolDefinition(
            "delete_automation",
            "Delete with history only if latest asks; exact revision.",
            DeleteAutomationArguments,
            _delete_automation,
            group="automations",
            label="Automation löschen",
            icon="delete_forever",
            actions=(_AUTOMATION_DELETE,),
        )

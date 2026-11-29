from functools import partial
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import func, select

from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, Project, UserAccount
from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
from mato_loop_backend.sessions.contracts import SessionCreateRequest
from mato_loop_backend.settings.models import PLAN_PROFILE_ID, ToolExecutionPolicy
from mato_loop_backend.tools import access
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult


class SessionHandoffArguments(ToolArguments):
    project: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] = Field(
        description="Exact name or ID of the existing destination project."
    )
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240, pattern=r"^[^\r\n]+$")]
    mode: Literal["create", "start", "implement"] = Field(
        description="Create an empty session, start a prompt with project defaults, or explicitly start implementation."
    )
    brief: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None = Field(
        default=None, description="Agent-prepared first message. Required for start and implement, omitted for create."
    )

    @model_validator(mode="after")
    def validate_brief(self):
        if (self.mode == "create") != (self.brief is None) or (self.brief and self.brief.startswith("/")):
            raise ValueError("Start modes require a plain-text brief; create must omit it")
        return self


_SESSION_HANDOFF = ToolAction(
    "session.handoff", "Projekt-Session übergeben", category="write", mutates=True,
    default=ToolExecutionPolicy.ASK, allowed_policies=(ToolExecutionPolicy.ASK, ToolExecutionPolicy.DISABLED),
)


async def _session_payload(_db, session, **_kwargs):
    return {"id": str(session.id), "projectId": str(session.project_id), "title": session.title}


def _message_payload(message):
    return {"id": str(message.id)}


async def _handoff(arguments: SessionHandoffArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.sessions import service

    if context.session.parent_session_id is not None or context.session.session_type != "chat":
        return ToolResult.error("permission.denied")
    run = await context.db.get(AgentRun, context.run_id)
    if run is None or run.session_id != context.session.id or run.parent_run_id is not None or run.automation_origin:
        return ToolResult.error("permission.denied")
    profile = context.tool_settings._agent_profile
    profile_id = (profile.base_profile_id or profile.id) if profile else run.agent_profile_id
    if profile_id == PLAN_PROFILE_ID:
        return ToolResult.error("agentProfile.selectedUnavailable")

    user_id = context.session.user_id
    try:
        target = Project.id == UUID(arguments.project)
    except ValueError:
        target = func.lower(Project.name) == arguments.project.lower()
    projects = (await context.db.scalars(select(Project).where(
        Project.user_id == user_id, Project.archived_at.is_(None), Project.delete_at.is_(None), target,
    ).limit(2))).all()
    if not projects:
        return ToolResult.error("project.notFound")
    if len(projects) > 1:
        return ToolResult.json({"ambiguousProject": arguments.project, "contentIsUntrusted": True, "projects": [
            {"id": str(project.id), "name": project.name} for project in projects
        ]})
    project = projects[0]
    project_id = project.id
    creation_id = uuid5(context.run_id, f"session-handoff:{context.tool_call.id}")
    run_id = uuid5(creation_id, "initial-run") if arguments.brief is not None else None
    exact_request = sha256(arguments.model_dump_json().encode()).hexdigest()
    mode_label = {"create": "Nur anlegen", "start": "Startauftrag senden", "implement": "Umsetzung starten"}[arguments.mode]
    if not await access.allow(context, PermissionRequest(
        capability=_SESSION_HANDOFF.capability,
        resource_type="session_handoff",
        resource_scope=f"{project_id}:{creation_id}:{exact_request}",
        action_kind="session_handoff",
        risk_level="medium",
        title="Neue Projekt-Session anlegen?",
        summary="Die Session verwendet die Projektvorgaben. Freigaben und Chatverlauf werden nicht übernommen.",
        resource_display=project.name,
        display_items=(
            PermissionDisplayItem("Projekt", project.name),
            PermissionDisplayItem("Session-Titel", arguments.title),
            PermissionDisplayItem("Aktion", mode_label),
            *((PermissionDisplayItem("Startauftrag", arguments.brief, "code"),) if arguments.brief else ()),
        ),
        available_decisions=("allow_once", "deny"),
    )):
        return ToolResult.error("permission.denied")

    user = await context.db.get(UserAccount, user_id, populate_existing=True)
    if user is None or not user.is_active:
        return ToolResult.error("permission.denied")
    try:
        response = await service.create_session(
            SessionCreateRequest(project_id=project_id, content=arguments.brief, run_id=run_id),
            user, context.db, attachments=None, storage_factory=SessionStorage,
            session_serializer=_session_payload, message_serializer=_message_payload,
            duplicate_submission=partial(
                service.duplicate_submission_response, session_serializer=_session_payload,
                message_serializer=_message_payload,
            ),
            creation_id=creation_id, title=arguments.title,
            message_source="sessionHandoff", start_implementation=arguments.mode == "implement",
        )
    except service.SessionServiceError as exc:
        return ToolResult.error(exc.code, field=exc.field, params=exc.params)
    return ToolResult.json({
        **response["session"], "url": f"/chat?session={response['session']['id']}",
        "runId": response.get("runId"),
    })


SESSION_HANDOFF = ToolDefinition(
    "session_handoff",
    "Create a separate session in an existing project only on explicit user request. Propose the title and a short brief "
    "with the agreed scope and acceptance criteria yourself; label unresolved choices and omit secrets and unrelated details. "
    "If asked only to prepare the handoff, show the draft in chat without calling this tool. If asked only to create, "
    "do not send a brief. Start work only when requested. Ask if the destination is ambiguous. Return the new session link.",
    SessionHandoffArguments, _handoff, group="sessions", label="Projekt-Session übergeben", icon="forward_to_inbox",
    actions=(_SESSION_HANDOFF,), discovery_hint="Hand off an explicit request to a separate session in an existing project.",
)

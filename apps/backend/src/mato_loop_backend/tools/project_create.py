from typing import Annotated
from uuid import uuid5

from pydantic import Field, StringConstraints

from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import Project, UserAccount
from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
from mato_loop_backend.project_creation import persist_project
from mato_loop_backend.tools import access
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult
from mato_loop_backend.tools.session_handoff import require_management_run


class ProjectCreateArguments(ToolArguments):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] = Field(
        pattern=r"^[^\r\n\x00]+$", description="Name of the new project."
    )


_PROJECT_CREATE = ToolAction(
    "project.create", "Projekt anlegen", category="write", mutates=True,
)


async def _create_project(arguments: ProjectCreateArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.sessions.service import SessionServiceError

    if not (await group_access(context.db, context.session.user_id)).allows("projects"):
        return ToolResult.error("auth.groupDenied")
    try:
        run = await require_management_run(context)
    except SessionServiceError as exc:
        return ToolResult.error(exc.code)
    project_id = uuid5(run.id, f"project-create:{context.tool_call.id}:{arguments.name}")
    if not await access.allow(context, PermissionRequest(
        capability=_PROJECT_CREATE.capability,
        resource_type="project_create", resource_scope=str(project_id), action_kind="project_create",
        risk_level="medium", title="Projekt anlegen?",
        summary="Rechner und Arbeitsverzeichnis bleiben leer. Es wird keine Session gestartet.",
        resource_display=arguments.name, display_items=(PermissionDisplayItem("Projektname", arguments.name),),
        available_decisions=("allow_once", "deny"),
    )):
        return ToolResult.error("permission.denied")
    db = context.db
    user_id = context.session.user_id
    user = await db.get(UserAccount, user_id, populate_existing=True, with_for_update={"key_share": True})
    if user is None or not user.is_active:
        await db.rollback()
        return ToolResult.error("permission.denied")
    if not (await group_access(db, user_id)).allows("projects"):
        await db.rollback()
        return ToolResult.error("auth.groupDenied")
    existing = await db.get(Project, project_id, populate_existing=True)
    if existing is None:
        await persist_project(db, id=project_id, user_id=user_id, name=arguments.name)
    else:
        await db.commit()
        if existing.user_id != user_id or existing.name != arguments.name or existing.delete_at or existing.archived_at:
            return ToolResult.error("http.conflict")
    return ToolResult.json({"id": str(project_id), "name": arguments.name, "url": f"/chat?project={project_id}"})


PROJECT_CREATE = ToolDefinition(
    "project_create",
    "Create a project only when explicitly requested. It has no computer, working directory, or sessions. "
    "Return its link. Use session_handoff separately for authorized work in it.",
    ProjectCreateArguments, _create_project, group="sessions", label="Projekt anlegen", icon="create_new_folder",
    actions=(_PROJECT_CREATE,),
)

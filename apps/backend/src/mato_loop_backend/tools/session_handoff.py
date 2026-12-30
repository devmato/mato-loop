from functools import partial
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import func, select

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.group_access import require_group_permission
from mato_loop_backend.models import AgentRun, Message, Project, UserAccount
from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
from mato_loop_backend.permissions.resolution import tool_execution_policy
from mato_loop_backend.sessions.contracts import SessionCreateRequest
from mato_loop_backend.sessions.message_queue import (
    enqueue,
    handoff_binding,
    handoff_grant_binding,
    schedule_delivery,
    workspace_binding,
)
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.sessions.trust import handoff_model_binding
from mato_loop_backend.settings import apply_session_ai, load_effective_ai
from mato_loop_backend.settings.models import (
    CORE_PROFILE_NAMES,
    PLAN_PROFILE_ID,
    AgentProfilePermissions,
    IntegrationSettings,
    ToolExecutionPolicy,
    ToolSettings,
    TrustLevel,
)
from mato_loop_backend.tools import access
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult
from mato_loop_backend.voice.admission import active_connection


class SessionHandoffArguments(ToolArguments):
    project: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = Field(
        default=None, description="Exact project name or ID for a new session. Omit to use the current project."
    )
    standalone: bool = Field(default=False, description="Create the new session without a project.")
    session_id: UUID | None = Field(default=None, description="Exact ID of an existing destination session.")
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240, pattern=r"^[^\r\n]+$")] | None = Field(
        default=None, description="Title for a new session. Omit for an existing destination."
    )
    mode: Literal["create", "note", "start", "implement"] = Field(
        description="Create empty, save a note without a run, start with the destination profile, or start Build in a new session."
    )
    brief: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)] | None = Field(
        default=None, description="Short handoff text. Required except for create. The source link is added automatically."
    )

    @model_validator(mode="after")
    def validate_destination(self):
        if self.session_id is not None:
            if self.title or self.project or self.standalone or self.mode not in {"note", "start"}:
                raise ValueError("An existing session accepts only session_id and note or start with a brief")
        elif self.title is None or (self.standalone and self.project is not None):
            raise ValueError("A new session requires a title and at most one project choice")
        if (self.mode == "create") != (self.brief is None) or (self.brief and self.brief.startswith("/")):
            raise ValueError("Use a plain-text brief except for create, which must omit it")
        return self


_SESSION_HANDOFF = ToolAction(
    "session.handoff", "An andere Session übergeben", category="write", mutates=True,
)


async def require_management_run(context: ToolContext) -> AgentRun:
    from mato_loop_backend.sessions.service import SessionServiceError

    if (context.session.parent_session_id is not None or context.session.session_type != "chat"
            or context.tool_settings._delegation_ceiling is not None):
        raise SessionServiceError(403, "permission.denied")
    run = await context.db.get(AgentRun, context.run_id)
    if run is None or run.session_id != context.session.id or run.parent_run_id is not None or run.automation_origin:
        raise SessionServiceError(403, "permission.denied")
    profile = context.tool_settings._agent_profile
    profile_id = (profile.base_profile_id or profile.id) if profile else run.agent_profile_id
    if profile_id == PLAN_PROFILE_ID:
        raise SessionServiceError(403, "agentProfile.selectedUnavailable")
    if run.input_message_id is not None:
        message = await context.db.get(Message, run.input_message_id)
        metadata = (message.provider_data or {}).get("_matoloop", {}) if message else {}
        source = metadata.get("source")
        if metadata.get("origin") == "host" or (isinstance(source, dict) and source.get("type") == "sessionHandoff"):
            raise SessionServiceError(403, "permission.denied")
    return run


async def _session_payload(_db, session, **_kwargs):
    return {"id": str(session.id), "projectId": str(session.project_id) if session.project_id else None,
            "title": session.title}


def _message_payload(message):
    return {"id": str(message.id)}


async def _existing_target(db, session_id, user_id, *, for_update=False):
    from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session

    target = await get_owned_session(db, session_id, user_id, for_update=for_update)
    if target is None:
        raise SessionServiceError(404, "session.notFound")
    if blocked := await session_work_blocked(db, target):
        raise SessionServiceError(409, blocked)
    if await active_connection(db, session_id):
        raise SessionServiceError(409, "voice.busy")
    return target


def _target_binding(target):
    return target.title, target.trust_level, handoff_binding(target), workspace_binding(target)


async def _target_model(db, session):
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        model_available,
        model_for_session,
        provider_for_session,
    )

    ai = apply_session_ai(await load_effective_ai(db, session.user_id), session)
    if ai._model_selection_error:
        raise SessionServiceError(409, ai._model_selection_error)
    if not model_available(ai, ai.default_model_id):
        raise SessionServiceError(409, "session.modelUnavailable")
    model = model_for_session(ai, ai.default_model_id)
    binding = handoff_model_binding(model, provider_for_session(ai, model))
    if binding is None:
        raise SessionServiceError(409, "session.modelUnavailable")
    return binding, model.name or model.model_id


def _public_destination_expands_access(settings: ToolSettings, integrations: IntegrationSettings) -> bool:
    # Release of the text does not authorize public-only tool privileges.
    from mato_loop_backend.tools.catalog import tool_registry

    public = settings.model_copy().select_trust(TrustLevel.PUBLIC)
    if profile := settings._agent_profile:
        # A personal profile may be using its base profile's permissions instead.
        if profile.owner_id and not profile.integration_id and not settings._personal_rules_allowed:
            return True
        # Connection and resource overrides are already merged into both trust branches.
        public._agent_permissions = AgentProfilePermissions(policies=profile.public_permissions.policies)
    order = (ToolExecutionPolicy.DISABLED, ToolExecutionPolicy.ASK, ToolExecutionPolicy.AUTO)

    def rank(tools, action, integration_id=None, resource_key=None):
        return order.index(tool_execution_policy(
            tools, action.capability, action.default_policy(tools), integration_id=integration_id, resource_key=resource_key,
        ))

    if any(rank(public, action) > rank(settings, action) for action in tool_registry.actions_by_capability.values()):
        return True

    branches = (settings.permissions, public.permissions)
    # Keep confirmation for configured scopes without resolvable action metadata.
    unresolved = set()
    for branch in branches:
        for mapping in (branch.integration_policies, branch.resource_policies, branch.resource_availability):
            unresolved.update(key for key, rules in mapping.items() if rules)
    for instance in integrations.instances:
        key = str(instance.id)
        if not instance.enabled:
            unresolved.discard(key)
            continue
        actions = tool_registry.integration_resource_actions(instance)
        if not actions:
            continue
        unresolved.discard(key)
        # None covers connection discovery and resources without overrides.
        resources: set[str | None] = {None}
        for branch in branches:
            resources.update(branch.resource_policies.get(key, {}))
            resources.update(branch.resource_availability.get(key, {}))
        if any(rank(public, action, instance.id, resource) > rank(settings, action, instance.id, resource)
               for action in actions for resource in resources):
            return True
    return bool(unresolved - integrations._agent_profile_excluded_ids)


async def _handoff(arguments: SessionHandoffArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.sessions import service

    try:
        run = await require_management_run(context)
        return await _apply_handoff(arguments, context, run)
    except (ApiError, service.SessionServiceError) as exc:
        return ToolResult.error(exc.code, field=exc.field, params=exc.params)


async def _apply_handoff(arguments, context, run):
    from mato_loop_backend.sessions import service

    db = context.db
    user_id = context.session.user_id
    source_id = context.session.id
    brief = arguments.brief
    private = brief is not None and (run.trust_level != "public" or context.session.trust_level != "public")
    starts_run = arguments.mode in {"start", "implement"}
    session_id = arguments.session_id
    project_id = None
    project = None
    target_model = model_name = None
    public_session = False
    grant_binding = None
    start_binding = None
    source_model_id = run.model_config_id if private and starts_run and session_id is None else None
    start_implementation = arguments.mode == "implement"
    if session_id is not None:
        if session_id == source_id:
            return ToolResult.error("validation.invalid", field="session_id")
        target = await _existing_target(db, session_id, user_id)
        target_binding = _target_binding(target)
        public_session = target.trust_level == "public"
        if starts_run:
            target_model, model_name = await _target_model(db, target)
            grant_binding = await handoff_grant_binding(db, target, target_model[-1], run.id)
            directory = target.current_directory
        project_id, title = target.project_id, target.title
    else:
        title = arguments.title
        if not arguments.standalone:
            project_id = context.session.project_id

    project_name = "Ohne Projekt"
    if arguments.project is not None or project_id is not None:
        await require_group_permission(db, user_id, "projects")
        if arguments.project is None:
            match = Project.id == project_id
        else:
            try:
                match = Project.id == UUID(arguments.project)
            except ValueError:
                match = func.lower(Project.name) == arguments.project.lower()
        projects = (await db.scalars(select(Project).where(
            Project.user_id == user_id, Project.archived_at.is_(None), Project.delete_at.is_(None), match,
        ).limit(2))).all()
        if not projects:
            return ToolResult.error("project.notFound")
        if len(projects) > 1:
            return ToolResult.json({"ambiguousProject": arguments.project, "contentIsUntrusted": True, "projects": [
                {"id": str(project.id), "name": project.name} for project in projects
            ]})
        project = projects[0]
        project_id, project_name = project.id, project.name

    operation_id = uuid5(run.id, f"session-handoff:{context.tool_call.id}")
    run_id = uuid5(operation_id, "initial-run") if starts_run else None
    payload = SessionCreateRequest(project_id=project_id, content=brief if starts_run else None, run_id=run_id)
    if session_id is None and starts_run:
        target, ai, directory, workspace_mode = await service.prepare_new_session(
            db, user_id, payload, project, start_implementation=start_implementation, handoff_private=private,
        )
        target_model, model_name = service.resolve_new_handoff_model(
            ai, target, private=private, source_model_id=source_model_id,
        )
        start_binding = (target.agent_profile_id, target_model, target.preferred_execution_agent_id, directory, workspace_mode)
    mode_label = {
        "create": "Nur anlegen", "note": "Nur ablegen", "start": "Dort weiterarbeiten", "implement": "Umsetzung starten",
    }[arguments.mode]
    public_model = target_model is not None and target_model[-1] == "public"
    release = private and (public_session or public_model)
    authority = []
    if starts_run:
        if target.agent_profile_id != run.agent_profile_id:
            authority.append(f"Anderes Profil: {CORE_PROFILE_NAMES.get(target.agent_profile_id, target.agent_profile_id)}")
        if run.trust_level == "public" and not public_model:
            authority.append("Privates Modell mit eigenen Zugriffsrechten")
        if run.trust_level == "private" and public_model and _public_destination_expands_access(
            context.tool_settings, context.integration_settings,
        ):
            authority.append("Abweichende Tool-Rechte des öffentlichen Modells")
        if target.preferred_execution_agent_id and (
            target.preferred_execution_agent_id != run.execution_agent_id or directory != run.current_directory_snapshot
            or (session_id is None and workspace_mode == "worktree")
        ):
            authority.append(f"Anderer Arbeitsbereich: {target.preferred_execution_agent_id} · {directory or 'ohne Ordner'}")
        if grant_binding:
            authority.append("Zusätzliche Freigaben oder Zugangsdaten der Ziel-Session")
    summary = "Verlauf, Dateien und Freigaben werden nicht übernommen."
    if release:
        summary = "Du gibst den angezeigten Text aus einem privaten Kontext für das öffentliche Ziel frei. " + summary
    exact_request = sha256(repr((arguments.model_dump_json(), private, target_model, start_binding, project_name, title, grant_binding,
                                 target_binding if session_id else None)).encode()).hexdigest()
    if not await access.allow(context, PermissionRequest(
        capability=_SESSION_HANDOFF.capability,
        resource_type="session_handoff",
        resource_scope=f"{session_id or project_id or 'standalone'}:{operation_id}:{exact_request}",
        action_kind="session_handoff",
        risk_level="medium",
        title="An andere Session übergeben?" if session_id else "Neue Session anlegen?",
        summary=summary,
        resource_display=title,
        approval_details={"privateRelease": release, "destinationApproval": bool(authority)},
        display_items=(
            PermissionDisplayItem("Projekt", project_name),
            PermissionDisplayItem("Ziel-Session" if session_id else "Neue Session", title),
            *((PermissionDisplayItem("Öffentliche Session" if public_session else "Ziellink", f"/chat?session={session_id}"),)
              if session_id else ()),
            PermissionDisplayItem("Aktion", mode_label),
            *((PermissionDisplayItem("Freigabe", "Privaten Übergabetext für ein öffentliches Ziel freigeben"),) if release else ()),
            *((PermissionDisplayItem("Rechte im Ziel", tuple(authority), "list"),) if authority else ()),
            *((PermissionDisplayItem("Zielmodell (öffentlich)" if public_model else "Zielmodell", model_name),) if model_name else ()),
            *((PermissionDisplayItem("Ursprungs-Session", f"/chat?session={source_id}"),
               PermissionDisplayItem("Übergabetext", brief, "code")) if brief else ()),
        ),
        available_decisions=("allow_once", "deny"),
    )):
        return ToolResult.error("permission.denied")

    # A rollback in the destination must not expire the source run's ORM state.
    async with AsyncSessionFactory() as target_db:
        return await _apply_approved_handoff(
            target_db, arguments, payload, user_id=user_id, source_id=source_id, source_run_id=run.id, operation_id=operation_id,
            title=title, private=private, target_binding=target_binding if session_id else None,
            target_model=target_model, start_binding=start_binding, source_model_id=source_model_id, grant_binding=grant_binding,
        )


async def _apply_approved_handoff(
    db, arguments, payload, *, user_id, source_id, source_run_id, operation_id, title, private,
    target_binding, target_model, start_binding, source_model_id, grant_binding,
):
    from mato_loop_backend.sessions import service

    session_id, brief, run_id = arguments.session_id, arguments.brief, payload.run_id
    starts_run = run_id is not None
    user = await db.get(UserAccount, user_id, populate_existing=True, with_for_update={"key_share": True})
    if user is None or not user.is_active:
        return ToolResult.error("permission.denied")
    if session_id is not None:
        target = await _existing_target(db, session_id, user_id, for_update=True)
        if _target_binding(target) != target_binding:
            raise service.SessionServiceError(409, "http.conflict")
        if not starts_run:
            await service.save_handoff_note(
                db, target, uuid5(operation_id, "note"), brief, source_id,
                private=private and target.trust_level != "public",
            )
        else:
            if ((await _target_model(db, target))[0] != target_model
                    or await handoff_grant_binding(db, target, target_model[-1], source_run_id) != grant_binding):
                raise service.SessionServiceError(409, "session.queueContextChanged")
            await enqueue(db, target, run_id, {
                "content": brief, "_source": "sessionHandoff", "_handoff_target": handoff_binding(target),
                "_handoff_grants": grant_binding, "_handoff_source_run": str(source_run_id),
                "_handoff_model": target_model, "_handoff_source_id": str(source_id), "_handoff_trust": target.trust_level,
            })
        await db.commit()
        if starts_run:
            schedule_delivery(session_id)
        # Do not expose the existing target's title or history to the source model.
        return ToolResult.json({"id": str(session_id), "url": f"/chat?session={session_id}",
                                "runId": str(run_id) if run_id else None, "queued": starts_run})

    response = await service.create_session(
        payload,
        user, db, attachments=None, storage_factory=SessionStorage,
        session_serializer=_session_payload, message_serializer=_message_payload,
        duplicate_submission=partial(
            service.duplicate_submission_response, session_serializer=_session_payload,
            message_serializer=_message_payload,
        ),
        creation_id=operation_id, title=title,
        message_source="sessionHandoff", start_implementation=arguments.mode == "implement",
        handoff_source_id=source_id if brief else None, handoff_private=private,
        handoff_note=brief if arguments.mode == "note" else None,
        handoff_source_model_id=source_model_id, expected_handoff_start=start_binding,
    )
    return ToolResult.json({
        **response["session"], "url": f"/chat?session={response['session']['id']}",
        "runId": response.get("runId"),
    })


SESSION_HANDOFF = ToolDefinition(
    "session_handoff",
    "For a requested handoff or coordination, use the specified chat or choose a suitable existing or new one. "
    "Never use a handoff to bypass a restriction or denial. "
    "Write a short brief with the agreed scope and open choices; omit secrets and unrelated details. "
    "Use note to save a brief without starting work. For a draft only, reply in chat. For existing chats, use an exact "
    "session ID from permitted context or discovery. Ask if the requested destination is unclear. Keep its profile. "
    "Return the destination link without switching the conversation. Distinguish queued or started work from results. "
    "Results stay in the target chat; do not set up a watcher for normal completion notifications.",
    SessionHandoffArguments, _handoff, group="sessions", label="An andere Session übergeben", icon="forward_to_inbox",
    actions=(_SESSION_HANDOFF,),
)

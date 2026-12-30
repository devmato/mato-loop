from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.permission_settings import SettingsApiScope, _load_scoped
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import FULL_ACCESS, GroupAccess, require_group
from mato_loop_backend.models import ChatSession, PermissionGrant, UserAccount
from mato_loop_backend.models.account import UserGroup
from mato_loop_backend.security import require_admin, require_user
from mato_loop_backend.settings import (
    AgentIdentitySettings,
    AgentProfile,
    AgentProfileOverrides,
    AgentProfilesSettings,
    CustomAgentProfile,
    IntegrationInstance,
    IntegrationSettings,
    SettingsStore,
    ToolSettings,
    UserAgentIdentitySettings,
    UserAgentProfilesSettings,
    load_effective_agent_profiles,
    load_effective_integrations,
    resolve_agent_persona,
    resolve_agent_profile,
    shipped_profiles,
)
from mato_loop_backend.settings.effective import (
    apply_group_tool_limits,
    apply_integration_permissions,
    apply_profile_tools,
    integration_profile_available,
    integration_tool_loading,
)
from mato_loop_backend.settings.models import (
    PROFILE_PERMISSION_FIELDS,
    AgentProfileAccessOverrides,
    BuiltinProfileOverrides,
    GeneralSettings,
    SubagentLimit,
    TrustLevel,
)
from mato_loop_backend.tools.actions import ToolAction

router = APIRouter(prefix="/agent-profiles", dependencies=[Depends(require_user)])
LEGACY_CONTENT_FIELDS = {"assistant_context", "temporary_files_enabled"}


def _camel_case(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(part.capitalize() for part in rest)


class AgentProfileRequest(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel_case, populate_by_name=True, extra="forbid"
    )

    name: str = Field(min_length=1, max_length=80)
    description: str = Field(max_length=500)
    base_profile_id: UUID
    overrides: AgentProfileOverrides

    @field_validator("name", "description", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class EnabledRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class SubagentLimitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_subagents: SubagentLimit = Field(alias="maxSubagents")


class DefaultProfileRequest(BaseModel):
    model_config = ConfigDict(alias_generator=_camel_case, populate_by_name=True, extra="forbid")

    profile_id: UUID


def _profile_payload(
    profile: AgentProfile,
    scope: Literal["instance", "personal", "integration"],
    instance_identity: AgentIdentitySettings,
    personal_identity: UserAgentIdentitySettings | None,
    stored: CustomAgentProfile | None = None,
) -> dict:
    return {
        **profile.model_dump(mode="json", by_alias=True),
        "scope": scope,
        "protected": stored is None or not profile.editable,
        "editable": profile.editable,
        "baseProfileId": str(stored.base_profile_id) if stored is not None else None,
        **(
            {"overrides": stored.overrides.model_dump(mode="json", by_alias=True, exclude_unset=True)}
            if stored is not None
            else {}
        ),
        "resolvedPersonaName": resolve_agent_persona(instance_identity, personal_identity, profile).name,
    }


def _integration_profile_payload(
    instance: IntegrationInstance,
    profile: AgentProfile,
    available: bool,
) -> dict:
    from mato_loop_backend.integrations.registry import integration_adapter

    adapter = integration_adapter(instance.integration_type, instance.adapter_type)
    own = instance.profile_permissions.get(profile.id)
    base = instance.profile_permissions.get(profile.base_profile_id)
    if adapter is not None and adapter.native_tool:
        source = "native"
    elif own is not None and own.available is not None:
        source = "profile"
    elif base is not None and base.available is not None:
        source = "base"
    elif profile.integration_id == instance.id:
        source = "selected"
    else:
        source = "default"
    profile_available = integration_profile_available(instance, profile)
    return {
        "id": str(profile.id),
        "name": profile.name,
        "available": profile_available,
        "effective": available and profile_available,
        "source": source,
        "toolLoading": integration_tool_loading(instance, profile),
    }


async def _response(
    db: AsyncSession,
    user: UserAccount,
    settings: AgentProfilesSettings | UserAgentProfilesSettings | None = None,
    scope: SettingsApiScope | None = None,
) -> dict:
    from mato_loop_backend.group_access import group_access

    effective = await load_effective_agent_profiles(db, user.id, include_personal=scope != "instance")
    group = await group_access(db, user.id)
    instance_profiles = await SettingsStore.load(db, AgentProfilesSettings)
    personal_profiles = await SettingsStore.load_optional(
        db, UserAgentProfilesSettings, user_id=user.id
    )
    stored = {
        profile.id: profile
        for profile in [
            *instance_profiles.profiles,
            *(personal_profiles.profiles if personal_profiles is not None else []),
        ]
    }
    builtins = {str(profile.id): profile for profile in shipped_profiles()}
    instance_identity = await SettingsStore.load(db, AgentIdentitySettings)
    personal_identity = await SettingsStore.load_optional(
        db, UserAgentIdentitySettings, user_id=user.id
    )
    if scope == "instance" or not group.personas:
        personal_identity = None
    integrations = (
        await SettingsStore.load(db, IntegrationSettings)
        if scope == "instance"
        else await load_effective_integrations(db, user.id)
    )
    effective_profiles = [
        _profile_payload(
            profile,
            "integration" if profile.integration_id is not None else (
                "personal" if profile.owner_id == user.id else "instance"
            ),
            instance_identity,
            personal_identity,
            stored.get(profile.id),
        )
        for profile in effective.profiles
    ]
    disabled_personal_profiles = []
    if scope == "personal" and not effective.personal_agents_enabled and not user.is_admin and personal_profiles is not None:
        base_ids = {profile.id for profile in shipped_profiles()}
        bases = {profile.id: profile for profile in effective.profiles if profile.id in base_ids}
        disabled_personal_profiles = [
            {
                **_profile_payload(
                    resolve_agent_profile(profile, bases[profile.base_profile_id], user.id),
                    "personal", instance_identity, personal_identity, profile,
                ),
                "effective": False,
            }
            for profile in personal_profiles.profiles
            if profile.base_profile_id in bases
        ]
    for profile in effective_profiles:
        builtin = builtins.get(profile["id"])
        if builtin is None:
            continue
        access = instance_profiles.builtin_access_overrides.get(builtin.id)
        profile.update(
            accessBaseline=builtin.model_dump(mode="json", by_alias=True),
            customized=builtin.id in instance_profiles.builtin_profile_overrides or bool(access and access.model_fields_set & LEGACY_CONTENT_FIELDS),
            overrides=access.model_dump(mode="json", by_alias=True) if access else {},
        )
    return {
        "defaultAgentProfileId": str(effective.default_profile_id),
        "personalAgentsEnabled": effective.personal_agents_enabled,
        "maxSubagents": instance_profiles.max_subagents,
        "personalToolPermissionsEnabled": group.toolRules,
        "integrations": [
            {
                "id": str(instance.id),
                "name": instance.name,
                "integrationType": instance.integration_type,
                "adapterType": instance.adapter_type,
                "enabled": instance.enabled,
                "available": instance.enabled and integrations.availability_for(
                    instance.adapter_type
                ).value != "disabled",
                "scope": "personal" if instance.owner_id == user.id else "instance",
                "profiles": [
                    _integration_profile_payload(
                        instance,
                        profile,
                        instance.enabled
                        and integrations.availability_for(instance.adapter_type).value
                        != "disabled",
                    )
                    | {
                        "scope": (
                            "personal" if profile.owner_id == user.id else "instance"
                        )
                    }
                    for profile in effective.profiles
                    if profile.enabled
                ],
            }
            for instance in integrations.instances
        ],
        "effectiveAgents": [profile for profile in effective_profiles if profile["enabled"]],
        "baseProfiles": [profile for profile in effective_profiles if profile["id"] in builtins],
        "agents": disabled_personal_profiles if disabled_personal_profiles else (
            effective_profiles if settings is None or scope is None else [
                profile for profile in effective_profiles if profile["scope"] == scope
            ]
        ),
    }


async def _profile_from_request(
    db: AsyncSession,
    user: UserAccount,
    owner_id: UUID | None,
    payload: AgentProfileRequest,
    *,
    profile_id: UUID | None = None,
    existing: CustomAgentProfile | None = None,
) -> CustomAgentProfile:
    from mato_loop_backend.group_access import group_access

    bases = {profile.id: profile for profile in shipped_profiles()}
    if payload.base_profile_id not in bases or (
        owner_id is not None and not (await group_access(db, owner_id)).permits("profiles", payload.base_profile_id)
    ):
        raise ApiError(422, "validation.invalidChoice", field="baseProfileId")
    overrides = payload.overrides
    if overrides.max_subagents is not None:
        instance = await SettingsStore.load(db, AgentProfilesSettings)
        previous = existing.overrides.max_subagents if existing else None
        if profile_id in bases and owner_id is None:
            stored = instance.builtin_profile_overrides.get(profile_id)
            previous = stored.max_subagents if stored and stored.max_subagents is not None else bases[profile_id].max_subagents
        if overrides.max_subagents > instance.max_subagents and overrides.max_subagents != previous:
            raise ApiError(422, "agentProfile.subagentLimit", field="maxSubagents", params={"maximum": instance.max_subagents})
    # Profile-content updates preserve permissions edited through the tool settings API.
    if PROFILE_PERMISSION_FIELDS & overrides.model_fields_set:
        raise ApiError(422, "tools.usePermissionSettings", field="overrides")
    values = overrides.model_dump(exclude_unset=True)
    if existing is not None:
        values.update(existing.overrides.model_dump(include=PROFILE_PERMISSION_FIELDS, exclude_unset=True))
    overrides = AgentProfileOverrides.model_validate(values)
    return CustomAgentProfile(
        id=profile_id or uuid4(),
        name=payload.name,
        description=payload.description,
        base_profile_id=payload.base_profile_id,
        overrides=overrides,
        enabled=existing.enabled if existing is not None else True,
    )


def _ensure_unique_name(
    settings: AgentProfilesSettings | UserAgentProfilesSettings,
    name: str,
    *,
    exclude_id: UUID | None = None,
) -> None:
    folded = name.strip().casefold()
    reserved_id = next(
        (
            profile.id
            for profile in shipped_profiles()
            if profile.name.casefold() == folded
        ),
        None,
    )
    if reserved_id is not None and exclude_id != reserved_id:
        raise ApiError(409, "agentProfile.defaultProtected")
    if any(
        profile.id != exclude_id and profile.name.casefold() == folded
        for profile in settings.profiles
    ):
        raise ApiError(409, "agentProfile.duplicate")


def _action_summary(actions: tuple[ToolAction, ...], tools: ToolSettings, integration_id: UUID | None = None) -> list[dict]:
    from mato_loop_backend.permissions.resolution import resolve_tool_execution_policy

    result = []
    for action in actions:
        decision = resolve_tool_execution_policy(
            tools, action.capability, action.default_policy(tools), integration_id=integration_id,
        )
        result.append({
            "label": action.label, "policy": decision.policy.value, "source": decision.source,
            **({"category": action.category} if integration_id is not None else {}),
        })
    return result


def _rights_rows(
    profiles: list[AgentProfile], instance: ToolSettings, integrations: IntegrationSettings,
    access: GroupAccess,
) -> dict:
    from mato_loop_backend.integrations.registry import integration_adapter
    from mato_loop_backend.tools.catalog import tool_registry

    limited = instance.model_copy(deep=True)
    apply_group_tool_limits(limited, access)
    group_limits = ToolSettings()
    apply_group_tool_limits(group_limits, access)
    computers = access.personalComputers or access.integratedComputer
    builtin_rows = {}
    connections = []
    actions = {}
    for item in integrations.instances:
        adapter = integration_adapter(item.integration_type, item.adapter_type)
        native = adapter.native_tool if adapter else None
        allowed = access.permits("integrations", item.id) and group_limits.tool_availability.get(native, True)
        available = item.enabled and integrations.availability_for(item.adapter_type).value != "disabled"
        connections.append({
            "id": str(item.id), "name": item.name, "integrationType": item.integration_type,
            "scope": "instance", "available": available, "excluded": not allowed, "profiles": [],
            "nativeTool": native,
        })
        if allowed and available:
            actions[item.id] = tool_registry.integration_resource_actions(item)

    for profile in profiles:
        tools = limited.model_copy(deep=True)
        apply_profile_tools(tools, profile)
        apply_integration_permissions(tools, integrations, profile.id, base_profile_id=profile.base_profile_id)
        active = set()
        for definition, enabled in tool_registry.builtin_access(tools):
            name = definition.name
            row = builtin_rows.setdefault(name, {
                "id": name, "name": definition.label or name, "icon": definition.icon, "profiles": [],
            })
            excluded = not group_limits.tool_availability.get(name, True) or (
                definition.tool_type == "computer" and not computers
            )
            if enabled and not excluded:
                active.add(name)
            source = "rules"
            if not limited.tool_availability.get(name, True):
                source = "instance"
            elif not tools.tool_availability.get(name, True):
                source = "profile"
            row["profiles"].append({
                "id": str(profile.id), "effective": enabled and not excluded, "excluded": excluded,
                "source": source,
                "actions": _action_summary(definition.actions, tools) if not excluded and source == "rules" else [],
            })
        for connection, item in zip(connections, integrations.instances, strict=True):
            available = connection["available"] and not connection["excluded"]
            if connection["nativeTool"]:
                available = available and connection["nativeTool"] in active
            cell = _integration_profile_payload(item, profile, available)
            if cell["effective"]:
                cell["actions"] = _action_summary(actions[item.id], tools, item.id)
            connection["profiles"].append(cell)
    return {"tools": list(builtin_rows.values()), "integrations": connections}


@router.get("/rights-overview")
async def rights_overview(
    admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    group_id: str | None = None,
    trust: TrustLevel = TrustLevel.PRIVATE,
) -> dict:
    """Preview saved shared rules, never the administrator's personal overrides or live grants."""
    access = FULL_ACCESS
    if group_id is not None:
        group = await require_group(db, group_id)
        if group.id != "admin":
            access = GroupAccess.model_validate(group.permissions)
    groups = await db.execute(select(UserGroup.id, UserGroup.name).order_by(UserGroup.name))
    effective = await load_effective_agent_profiles(db, admin.id, include_personal=False, include_integrations=False)
    profiles = [p for p in effective.profiles if p.enabled and access.permits("profiles", p.id)]
    general = await SettingsStore.load(db, GeneralSettings)
    tools = (await SettingsStore.load(db, ToolSettings)).model_copy(deep=True)
    tools.select_trust(trust if general.model_trust_enabled else TrustLevel.PRIVATE)
    integrations = await SettingsStore.load(db, IntegrationSettings)
    return {
        "groups": [{"id": key, "name": name} for key, name in groups],
        "profiles": [{"id": str(p.id), "name": p.name} for p in profiles],
        **_rights_rows(profiles, tools, integrations, access),
    }


@router.get("")
async def list_agent_profiles(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope | None = None,
) -> dict:
    if scope is None:
        return await _response(db, user)
    if scope == "personal":
        settings = await SettingsStore.load(
            db, UserAgentProfilesSettings, user_id=user.id
        )
    else:
        settings, _owner_id = await _load_scoped(db, scope, user)
    return await _response(db, user, settings, scope)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_agent_profile(
    payload: AgentProfileRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "personal",
) -> dict:
    settings, owner_id = await _load_scoped(db, scope, user, for_update=True)
    profile = await _profile_from_request(db, user, owner_id, payload)
    _ensure_unique_name(settings, profile.name)
    limit = 20 if owner_id is not None else 99
    if len(settings.profiles) >= limit:
        raise ApiError(409, "agentProfile.limitReached")
    settings.profiles.append(profile)
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()
    result = await _response(db, user, settings, scope)
    result["agentProfileId"] = str(profile.id)
    return result


@router.put("/{profile_id}")
async def update_agent_profile(
    profile_id: UUID,
    payload: AgentProfileRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "personal",
) -> dict:
    settings, owner_id = await _load_scoped(db, scope, user, for_update=True)
    builtin = next((item for item in shipped_profiles() if item.id == profile_id), None)
    if builtin:
        if owner_id is not None or payload.name != builtin.name or payload.base_profile_id != profile_id:
            raise ApiError(409, "agentProfile.defaultProtected")
        profile = await _profile_from_request(db, user, owner_id, payload, profile_id=profile_id)
        values = profile.overrides.model_dump(exclude_unset=True)
        values["description"] = profile.description
        changes = {key: value for key, value in values.items() if value != getattr(builtin, key)}
        if changes:
            settings.builtin_profile_overrides[profile_id] = BuiltinProfileOverrides.model_validate(changes)
        else:
            settings.builtin_profile_overrides.pop(profile_id, None)
        access = settings.builtin_access_overrides.get(profile_id)
        if access and access.model_fields_set & LEGACY_CONTENT_FIELDS:
            settings.builtin_access_overrides[profile_id] = AgentProfileAccessOverrides.model_validate(
                access.model_dump(exclude=LEGACY_CONTENT_FIELDS)
            )
        await SettingsStore.save(db, settings)
        await db.commit()
        return await _response(db, user, settings, scope)
    index = next(
        (
            index
            for index, profile in enumerate(settings.profiles)
            if profile.id == profile_id
        ),
        None,
    )
    if index is None:
        raise ApiError(404, "agentProfile.notFound")
    replacement = await _profile_from_request(
        db,
        user,
        owner_id,
        payload,
        profile_id=profile_id,
        existing=settings.profiles[index],
    )
    _ensure_unique_name(settings, replacement.name, exclude_id=profile_id)
    settings.profiles[index] = replacement
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()
    return await _response(db, user, settings, scope)


@router.patch("/{profile_id}/enabled")
async def set_agent_profile_enabled(
    profile_id: UUID,
    payload: EnabledRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "personal",
) -> dict:
    settings, owner_id = await _load_scoped(db, scope, user, for_update=True)
    if isinstance(settings, AgentProfilesSettings) and profile_id == settings.default_profile_id and not payload.enabled:
        raise ApiError(409, "agentProfile.defaultMustBeActive")
    if profile_id in {profile.id for profile in shipped_profiles()}:
        if not isinstance(settings, AgentProfilesSettings):
            raise ApiError(409, "agentProfile.defaultProtected")
        settings.builtin_enabled[profile_id] = payload.enabled
        await SettingsStore.save(db, settings)
        await db.commit()
        return await _response(db, user, settings, scope)
    profile = next((item for item in settings.profiles if item.id == profile_id), None)
    if profile is None:
        raise ApiError(404, "agentProfile.notFound")
    profile.enabled = payload.enabled
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()
    return await _response(db, user, settings, scope)


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent_profile(
    profile_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: SettingsApiScope = "personal",
) -> None:
    settings, owner_id = await _load_scoped(db, scope, user, for_update=True)
    if isinstance(settings, AgentProfilesSettings) and profile_id == settings.default_profile_id:
        raise ApiError(409, "agentProfile.defaultMustBeActive")
    if profile_id in {profile.id for profile in shipped_profiles()}:
        raise ApiError(409, "agentProfile.defaultProtected")
    profile = next((item for item in settings.profiles if item.id == profile_id), None)
    if profile is None:
        raise ApiError(404, "agentProfile.notFound")
    sessions = list(
        (
            await db.scalars(
                select(ChatSession)
                .where(
                    ChatSession.agent_profile_id == profile_id,
                    *([ChatSession.user_id == user.id] if owner_id is not None else []),
                )
                .with_for_update()
            )
        ).all()
    )
    if sessions:
        session_ids = [session.id for session in sessions]
        await db.execute(
            delete(PermissionGrant).where(PermissionGrant.session_id.in_(session_ids))
        )
        for session in sessions:
            session.agent_profile_id = (await SettingsStore.load(db, AgentProfilesSettings)).default_profile_id
    settings.profiles.remove(profile)
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()


@router.patch("/max-subagents")
async def set_max_subagents(
    payload: SubagentLimitRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    settings, _ = await _load_scoped(db, "instance", user, for_update=True)
    settings.max_subagents = payload.max_subagents
    await SettingsStore.save(db, settings)
    await db.commit()
    return {"maxSubagents": settings.max_subagents}


@router.patch("/default")
async def set_default_agent_profile(
    payload: DefaultProfileRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    settings, _ = await _load_scoped(db, "instance", user, for_update=True)
    profiles = await load_effective_agent_profiles(db, user.id, include_personal=False, include_integrations=False)
    if not any(profile.id == payload.profile_id and profile.enabled for profile in profiles.profiles):
        raise ApiError(409, "agentProfile.defaultMustBeActive")
    settings.default_profile_id = payload.profile_id
    await SettingsStore.save(db, settings)
    await db.commit()
    return await _response(db, user, settings, "instance")

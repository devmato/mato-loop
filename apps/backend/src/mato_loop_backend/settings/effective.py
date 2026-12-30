from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import ExecutionAgent, UserAccount
from mato_loop_backend.settings.models import (
    GENERAL_PROFILE_ID,
    AgentIdentitySettings,
    AgentProfile,
    AgentProfilePermissions,
    AgentProfilesSettings,
    AiProviderSettings,
    AiSettings,
    EffectiveAgentIdentity,
    GeneralSettings,
    IntegrationAdapterAvailability,
    IntegrationInstance,
    IntegrationPermissions,
    IntegrationSettings,
    ModelDefaults,
    ModelDefaultsSettings,
    PersonaProfile,
    ToolExecutionPolicy,
    ToolSettings,
    TrustLevel,
    UserAgentIdentitySettings,
    UserAgentProfilesSettings,
    UserAiSettings,
    UserIntegrationSettings,
    UserModelDefaultsSettings,
    UserToolSettings,
    effective_model_trust,
    resolve_agent_profile,
)
from mato_loop_backend.settings.session_profiles import ChatModelOverride, SessionProfileSnapshot
from mato_loop_backend.settings.store import SettingsStore

if TYPE_CHECKING:
    from mato_loop_backend.group_access import GroupAccess
    from mato_loop_backend.models import ChatSession

def _session_choices(settings: AiSettings, session: ChatSession, configuration: SessionProfileSnapshot, agent_id: UUID):
    from mato_loop_backend.providers.settings_service import retired_model

    override = configuration.agent_models.get(agent_id) or ChatModelOverride()
    profile_override = settings.profile_models.get(agent_id) or ChatModelOverride()
    choices = (override, ChatModelOverride(model_id=session.model_config_id, reasoning_effort=session.reasoning_effort),
               profile_override, ChatModelOverride(model_id=settings.default_model_id, reasoning_effort=settings.reasoning_effort))
    # A revoked session choice is not a retired model: do not silently reroute the chat.
    valid = [index for index, choice in enumerate(choices) if choice.model_id is None
             or choice.model_id in settings._restricted_model_ids or not retired_model(settings, choice.model_id)]
    selected = next((index for index in valid if choices[index].model_id is not None), None)
    return choices, valid, selected


def _chat_destination(settings: AiSettings, model_id: UUID | None):
    from mato_loop_backend.providers.settings_service import available_model

    model = available_model(settings, model_id)
    provider = next((item for item in settings.providers if model and item.id == model.provider_id), None)
    return model, provider


def session_model_trust(settings: AiSettings, session: ChatSession) -> TrustLevel | None:
    configuration = SessionProfileSnapshot.model_validate(session.session_profile or {})
    choices, _, selected = _session_choices(settings, session, configuration, session.agent_profile_id)
    if selected is None:
        return None
    model, provider = _chat_destination(settings, choices[selected].model_id)
    return effective_model_trust(provider, model) if model and provider else None


def apply_session_ai(
    settings: AiSettings, session: ChatSession, profile_id: UUID | None = None, *, previous: TrustLevel | None = None,
) -> AiSettings:
    """Resolve chat settings. Only an explicit switch supplies the previous model class."""
    from mato_loop_backend.providers.reasoning import configured_reasoning_profile

    effective = settings.model_copy(deep=True)
    configuration = SessionProfileSnapshot.model_validate(session.session_profile or {})
    agent_id = profile_id or session.agent_profile_id
    choices, valid, selected = _session_choices(settings, session, configuration, agent_id)
    effective.default_model_id = choices[selected].model_id if selected is not None else None
    model, provider = _chat_destination(settings, effective.default_model_id)
    target = effective_model_trust(provider, model) if model and provider else None
    effective._model_selection_error = (
        "session.modelSelectionRequired" if effective.default_model_id in settings._restricted_model_ids else None
    )
    if selected is not None and target == TrustLevel.PUBLIC:
        private = session.trust_level == TrustLevel.PRIVATE
        # A default or a fallback after retirement is not an explicit session choice.
        fallback = selected >= 2 or any(index not in valid for index in range(selected))
        if settings._public_model_switch == "block" and (private or previous == TrustLevel.PRIVATE):
            effective._model_selection_error = "session.privateModelRequired"
        elif agent_id in configuration.model_reselection_agent_ids or (private and fallback):
            effective._model_selection_error = "session.modelSelectionRequired"
    if effective._model_selection_error:
        effective.default_model_id = None
        effective.reasoning_effort = None
        return effective
    effort_index = next((index for index in valid if choices[index].reasoning_effort is not None), None)
    effective.reasoning_effort = choices[effort_index].reasoning_effort if effort_index is not None else None
    inherited_reasoning = effort_index is not None and effort_index >= 2
    if effective.reasoning_effort is not None and inherited_reasoning:
        profile = configured_reasoning_profile(model) if model else None
        if not (provider and (
            provider.adapter_type in {"openai-codex", "lemonade"}
            or provider.config.get("api_type", "chat_completions") == "chat_completions"
            or profile and profile.supports_responses
        )):
            profile = None
        if profile is None or effective.reasoning_effort not in profile.options:
            effective.reasoning_effort = None
    if previous is not None and target is not None and previous != target:
        if settings._session_trust_on_switch == "follow" or (
            settings._session_trust_on_switch == "private" and target == TrustLevel.PRIVATE
        ):
            session.trust_level = target.value
    return effective


def session_agent_allowed(session: ChatSession, profile_id: UUID) -> bool:
    configuration = SessionProfileSnapshot.model_validate(session.session_profile or {})
    return configuration.agent_ids is None or profile_id in configuration.agent_ids

_INTEGRATION_TOOL_FIELDS = (
    "resource_labels",
    "default_calendar",
    "default_task_list",
)


async def is_admin_account(db: AsyncSession, user_id: UUID) -> bool:
    user = await db.get(UserAccount, user_id, populate_existing=True)
    return user is not None and getattr(user, "is_admin", False) is True


async def default_agent_profile_id(db: AsyncSession, user_id: UUID) -> UUID:
    return (await load_effective_agent_profiles(db, user_id, include_integrations=False)).default_profile_id


async def personal_skills_allowed(db: AsyncSession, user_id: UUID) -> bool:
    from mato_loop_backend.group_access import group_access

    return (await group_access(db, user_id)).skills


def resolve_agent_persona(
    instance: AgentIdentitySettings,
    personal: UserAgentIdentitySettings | None,
    agent_profile: AgentProfile | None,
) -> PersonaProfile:
    catalog = {persona.id: persona for persona in instance.personas}
    selected = instance.default_persona_id
    if agent_profile is not None:
        if agent_profile.owner_id is None:
            selected = instance.profile_personas.get(agent_profile.id, selected)
    if personal is not None:
        own = {persona.id: persona for persona in personal.personas}
        available = {**catalog, **own}
        if agent_profile is not None:
            personal_id = personal.profile_personas.get(agent_profile.id)
            if personal_id in available:
                return available[personal_id].model_copy(deep=True)
        if personal.default_persona_id in own:
            return own[personal.default_persona_id].model_copy(deep=True)
    return catalog.get(selected, catalog[instance.default_persona_id]).model_copy(deep=True)


async def load_effective_agent_identity(
    db: AsyncSession,
    user_id: UUID,
    agent_profile: AgentProfile | None = None,
    *,
    for_update: bool = False,
) -> EffectiveAgentIdentity:
    from mato_loop_backend.group_access import group_access

    instance = await SettingsStore.load(
        db, AgentIdentitySettings, for_update=for_update
    )
    allowed = (await group_access(db, user_id)).personas
    personal = await SettingsStore.load_optional(
        db, UserAgentIdentitySettings, user_id=user_id, for_update=for_update
    ) if allowed else None
    display_name = instance.display_name
    if personal is not None and personal.display_name is not None:
        display_name = personal.display_name

    return EffectiveAgentIdentity(
        display_name=display_name,
        persona=resolve_agent_persona(instance, personal, agent_profile),
        personal_display_name_enabled=allowed,
        persona_editable=allowed and agent_profile is not None,
    )


async def initialize_subagent_default(db: AsyncSession) -> None:
    """Preserve active-model inheritance on upgrade, including untouched instance defaults."""
    defaults = await SettingsStore.load(db, ModelDefaultsSettings, for_update=True)
    if defaults.subagent_model_id is not None or "subagent_inheritance" in defaults.model_fields_set:
        return
    existing = await db.scalar(select(UserAccount.id).limit(1))
    defaults.subagent_inheritance = "active" if existing is not None else "session"
    await SettingsStore.save(db, defaults)


async def load_effective_ai(db: AsyncSession, user_id: UUID, *, include_personal: bool = True) -> AiSettings:
    from mato_loop_backend.group_access import group_access
    from mato_loop_backend.providers.settings_service import (
        permitted_inventory,
        without_retired_defaults,
    )

    access = await group_access(db, user_id)
    shared = await SettingsStore.load(db, AiProviderSettings)
    inventory = permitted_inventory(shared, access)
    defaults = await SettingsStore.load_optional(db, ModelDefaultsSettings) or ModelDefaultsSettings()
    defaults = without_retired_defaults(inventory, defaults)
    instance = AiSettings.model_validate({**inventory.model_dump(include=set(AiProviderSettings.model_fields)),
                                         **defaults.model_dump(include=set(ModelDefaults.model_fields), exclude_none=True)})
    personal_defaults = None
    if include_personal and access.modelDefaults:
        personal_defaults = await SettingsStore.load_optional(db, UserModelDefaultsSettings, user_id=user_id)
    personal = await SettingsStore.load_optional(db, UserAiSettings, user_id=user_id) if include_personal else None
    for provider in instance.providers:
        provider.owner_id = None
    instance._restricted_model_ids = {m.id for m in shared.models} - {m.id for m in inventory.models}
    if personal is not None and not access.allows("personalProviders"):
        instance._restricted_model_ids.update(m.id for m in personal.models)
    elif personal is not None:
        personal = personal.model_copy(deep=True)
        personal_provider_ids = {provider.id for provider in personal.providers}
        for provider in personal.providers:
            provider.owner_id = user_id
        instance.providers.extend(personal.providers)
        instance.models.extend(
            model for model in personal.models if model.provider_id in personal_provider_ids
        )

    if personal_defaults is not None:
        personal_defaults = without_retired_defaults(instance, personal_defaults)
        # A personal choice replaces the entire global selection, not just one field.
        if personal_defaults.subagent_inheritance or personal_defaults.subagent_model_id:
            instance.subagent_inheritance = personal_defaults.subagent_inheritance
            instance.subagent_model_id = personal_defaults.subagent_model_id
        for field in set(ModelDefaults.model_fields) - {
            "profile_models", "speech_generation_voices", "subagent_model_id", "subagent_inheritance",
        }:
            if (value := getattr(personal_defaults, field)) is not None:
                setattr(instance, field, value)
        instance.speech_generation_voices.update(personal_defaults.speech_generation_voices)
        for profile_id, choice in personal_defaults.profile_models.items():
            fields = choice.model_dump(exclude_none=True)
            inherited = instance.profile_models.get(profile_id) or ChatModelOverride()
            instance.profile_models[profile_id] = inherited.model_copy(update=fields)

    general = await SettingsStore.load_optional(db, GeneralSettings) or GeneralSettings()
    instance._background_compaction_enabled = general.background_compaction_enabled
    instance._public_model_switch = general.public_model_switch if general.model_trust_enabled else "allow"
    instance._session_trust_on_switch = general.session_trust_on_switch if general.model_trust_enabled else "keep"
    if not general.model_trust_enabled:
        for provider in instance.providers:
            provider.trust_level = TrustLevel.PRIVATE
        for model in instance.models:
            model.trust_level = TrustLevel.PRIVATE
    else:
        from mato_loop_backend.providers.adaptive_config import adaptive_trust

        virtual = {p.id: p for p in instance.providers if p.adapter_type == "adaptive"}
        for model in instance.models:
            if model.provider_id in virtual:
                model.trust_level = adaptive_trust(instance, virtual[model.provider_id], model)

    return instance


def supports_personal_permission_rules(instance: IntegrationInstance) -> bool:
    """Global connections whose account belongs to each user accept per-user action rules."""
    return (
        instance.integration_type == "microsoft365"
        and instance.adapter_type == "microsoft_graph"
        and (instance.config.get("user_scoped") is True or instance.owner_id is None)
    )


def apply_personal_permission_rules(
    permissions: IntegrationPermissions, rules: IntegrationPermissions | None
) -> None:
    """Overlay per-user action rules without lifting administrator-disabled actions."""
    if rules is None:
        return
    disabled = ToolExecutionPolicy.DISABLED
    for field in ("private_permissions", "public_permissions"):
        target = getattr(permissions, field)
        personal = getattr(rules, field)
        locked = {key for key, value in target.policies.items() if value == disabled}
        for capability, policy in personal.policies.items():
            if capability not in locked:
                target.policies[capability] = policy
        for key, values in personal.resource_policies.items():
            current = target.resource_policies.get(key, {})
            allowed = {
                capability: policy for capability, policy in values.items()
                if capability not in locked and current.get(capability) != disabled
            }
            if allowed:
                target.resource_policies[key] = current | allowed


async def load_effective_integrations(
    db: AsyncSession, user_id: UUID
) -> IntegrationSettings:
    from mato_loop_backend.group_access import group_access
    from mato_loop_backend.integrations.registry import integration_adapter

    access = await group_access(db, user_id)
    instance = (await SettingsStore.load(db, IntegrationSettings)).model_copy(deep=True)
    instance.instances = [item for item in instance.instances if access.permits("integrations", item.id)]
    personal = await SettingsStore.load_optional(
        db, UserIntegrationSettings, user_id=user_id
    )
    personal_rules = personal.shared_permissions if personal is not None and access.allows("toolRules") else {}
    for item in instance.instances:
        if not supports_personal_permission_rules(item):
            item.owner_id = None
            continue
        from mato_loop_backend.integrations.microsoft365.oauth import delegated_payload

        item.config["user_scoped"] = True
        item.owner_id = user_id
        payload, _credential = await delegated_payload(db, item, user_id)
        item.config = payload.config.model_dump(mode="json")
        apply_personal_permission_rules(item.permissions, personal_rules.get(item.id))
    instance.instances = [
        item
        for item in instance.instances
        if instance.availability_for(item.adapter_type)
        != IntegrationAdapterAvailability.DISABLED
        and not (
            (adapter := integration_adapter(item.integration_type, item.adapter_type))
            and adapter.personal_only
        )
    ]

    if personal is None:
        personal_instances = []
    else:
        personal_instances = [
            item for item in personal.model_copy(deep=True).instances
            if access.personal_adapter_allowed(item.adapter_type)
        ]
    admin_personal = await is_admin_account(db, user_id) if any(
        instance.availability_for(item.adapter_type) == IntegrationAdapterAvailability.INSTANCE_ONLY
        for item in personal_instances
    ) else False
    for item in personal_instances:
        adapter = integration_adapter(item.integration_type, item.adapter_type)
        if (
            item.integration_type == "microsoft365"
            and item.adapter_type == "microsoft_graph"
        ):
            continue
        if adapter is not None and adapter.instance_only:
            continue
        if (
            instance.availability_for(item.adapter_type)
            != IntegrationAdapterAvailability.FULL
            and not (admin_personal and instance.availability_for(item.adapter_type) == IntegrationAdapterAvailability.INSTANCE_ONLY)
        ):
            continue
        item.owner_id = user_id
        if not access.allows("toolRules"):
            item.permissions = IntegrationPermissions()
            item.profile_permissions = {}
        instance.instances.append(item)

    agent_ids = {
        item.execution_agent_id
        for item in instance.instances
        if item.execution_agent_id is not None
    }
    if agent_ids:
        from mato_loop_backend.group_access import integration_agents

        query = integration_agents(user_id, access).with_only_columns(ExecutionAgent.id)
        owned_agent_ids = set((await db.scalars(query.where(ExecutionAgent.id.in_(agent_ids)))).all())
        instance.instances = [
            item
            for item in instance.instances
            if item.execution_agent_id is None
            or item.execution_agent_id in owned_agent_ids
        ]
    return instance


def integration_tool_loading(instance: IntegrationInstance, profile: AgentProfile | None) -> str:
    if profile is not None:
        for profile_id in (profile.id, profile.base_profile_id):
            override = instance.profile_permissions.get(profile_id)
            if override is not None and override.tool_loading is not None:
                return override.tool_loading
    mode = instance.permissions.tool_loading or (profile.integration_tool_loading if profile else "on_demand")
    if mode == "native":
        from mato_loop_backend.integrations.registry import integration_adapter

        adapter = integration_adapter(instance.integration_type, instance.adapter_type)
        return "all" if adapter is not None and adapter.integration_type != "mcp" else "on_demand"
    return mode


def integration_profile_available(instance: IntegrationInstance, profile: AgentProfile) -> bool:
    from mato_loop_backend.integrations.registry import integration_adapter

    adapter = integration_adapter(instance.integration_type, instance.adapter_type)
    if adapter is not None and adapter.native_tool:
        return True
    override = instance.profile_permissions.get(profile.id)
    if override is not None and override.available is not None:
        return override.available
    base = instance.profile_permissions.get(profile.base_profile_id)
    return base.available if base is not None and base.available is not None else (
        profile.integration_id == instance.id or profile.integrations_enabled_by_default
    )


def filter_agent_profile_integrations(
    settings: IntegrationSettings,
    profile: AgentProfile | None,
    *,
    allowed_ids: Collection[UUID | str] | None = None,
) -> IntegrationSettings:
    """Filter a runtime copy without changing integration enablement or policies."""
    effective = settings.model_copy(deep=True)
    ceiling = {str(value) for value in allowed_ids} if allowed_ids is not None else None
    effective.instances = [
        item for item in effective.instances
        if (ceiling is None or str(item.id) in ceiling)
        and (
            profile is None
            or integration_profile_available(item, profile)
        )
    ]
    selected_ids = {item.id for item in effective.instances}
    effective._agent_profile_excluded_ids |= frozenset(
        str(item.id) for item in settings.instances
        if item.id not in selected_ids
    )
    return effective


def apply_group_tool_limits(instance: ToolSettings, access: GroupAccess) -> None:
    instance._personal_rules_allowed = access.toolRules
    for key, names in (
        ("variables", ("variable_read", "variable_write")),
        ("memory", ("memory_browse", "memory_retrieve", "memory_write")),
        ("projects", ("project_create",)),
        ("skills", ("save_skill", "edit_skill")),
        ("automations", ("list_automations", "get_automation", "create_automation", "edit_automation", "run_automation", "delete_automation")),
    ):
        if not access.allows(key):
            instance.tool_availability.update(dict.fromkeys(names, False))
    if not (access.personalComputers or access.integratedComputer):
        instance.tool_availability.update(dict.fromkeys(("list_execution_agents", "select_execution_agent"), False))
    if not access.allows("web"):
        instance.tool_availability.update(dict.fromkeys(("web_search", "webfetch", "download_file", "fetch_transcript"), False))
        for branch in (instance.private_permissions, instance.public_permissions):
            branch.policies.update(dict.fromkeys(("network.search", "network.fetch"), ToolExecutionPolicy.DISABLED))
    if not instance.tool_availability.get("browser", True):
        from mato_loop_backend.integrations.browser.adapter import BROWSER_TOOL_ACTIONS

        instance.tool_availability.update(dict.fromkeys(BROWSER_TOOL_ACTIONS, False))


async def load_effective_tools(
    db: AsyncSession, user_id: UUID, trust_level: TrustLevel = TrustLevel.PUBLIC
) -> ToolSettings:
    from mato_loop_backend.group_access import group_access
    from mato_loop_backend.tools.catalog import tool_registry

    access = await group_access(db, user_id)
    instance = (await SettingsStore.load(db, ToolSettings)).model_copy(deep=True)
    apply_group_tool_limits(instance, access)
    personal = await SettingsStore.load_optional(db, UserToolSettings, user_id=user_id)
    if personal is not None:
        shared_labels = instance.resource_labels
        for field in _INTEGRATION_TOOL_FIELDS:
            setattr(instance, field, getattr(personal, field))
        # Personal settings may contain old copies of shared integration labels.
        instance.resource_labels = personal.resource_labels | shared_labels
    for branch in (instance.private_permissions, instance.public_permissions):
        branch.policies = {key: value for key, value in branch.policies.items() if key in tool_registry.actions_by_capability}
        branch.integration_policies = {}
        branch.resource_policies = {}
        branch.resource_availability = {}
    return instance.select_trust(trust_level)


def apply_integration_permissions(
    tools: ToolSettings, integrations: IntegrationSettings, profile_id: UUID | None = None,
    *, base_profile_id: UUID | None = None,
) -> None:
    for field in ("private_permissions", "public_permissions"):
        target = getattr(tools, field)
        target.integration_policies = {}
        target.resource_policies = {}
        target.resource_availability = {}
        for instance in integrations.instances:
            branch = getattr(instance.permissions, field)
            policies = dict(branch.policies)
            resources = {key: dict(value) for key, value in branch.resource_policies.items()}
            availability = dict(instance.permissions.resource_availability)
            for selected_id in dict.fromkeys((base_profile_id, profile_id)):
                override = instance.profile_permissions.get(selected_id)
                if override is None:
                    continue
                selected = getattr(override, field)
                policies.update(selected.policies)
                for key, value in selected.resource_policies.items():
                    resources.setdefault(key, {}).update(value)
                availability.update(override.resource_availability)
            target.integration_policies[str(instance.id)] = policies
            target.resource_policies[str(instance.id)] = resources
            target.resource_availability[str(instance.id)] = availability


def personal_integration_tool_settings(instance: ToolSettings) -> UserToolSettings:
    return UserToolSettings.model_validate(instance.model_dump(include=set(_INTEGRATION_TOOL_FIELDS)))


class AgentProfileUnavailable(Exception):
    pass


def shipped_profiles() -> list[AgentProfile]:
    from mato_loop_backend.settings.models import core_profiles

    return core_profiles()


@dataclass
class EffectiveAgentProfiles:
    personal_agents_enabled: bool
    profiles: list[AgentProfile]
    default_profile_id: UUID = GENERAL_PROFILE_ID
    max_subagents: int = 8


async def _load_integration_profiles(db: AsyncSession, user_id: UUID) -> tuple[AgentProfile, ...]:
    from mato_loop_backend.integrations.registry import effective_integration_contributions

    integrations = await load_effective_integrations(db, user_id)
    profiles = effective_integration_contributions(integrations).agent_profiles
    for profile in profiles:
        profile.owner_id = user_id
    return profiles


async def load_effective_agent_profiles(
    db: AsyncSession,
    user_id: UUID,
    *,
    for_update: bool = False,
    include_personal: bool = True,
    include_integrations: bool = True,
) -> EffectiveAgentProfiles:
    from mato_loop_backend.group_access import group_access
    from mato_loop_backend.settings.models import apply_profile_overrides

    access = await group_access(db, user_id)
    instance = await SettingsStore.load_optional(
        db, AgentProfilesSettings, for_update=for_update
    ) or AgentProfilesSettings()
    shipped = shipped_profiles()
    personal = (
        await SettingsStore.load_optional(db, UserAgentProfilesSettings, user_id=user_id, for_update=for_update)
        if include_personal and access.personalProfiles else None
    )
    for overrides in (instance.builtin_access_overrides, instance.builtin_profile_overrides):
        shipped = [apply_profile_overrides(p, overrides[p.id]) if p.id in overrides else p for p in shipped]
    bases = {profile.id: profile for profile in shipped}
    for profile in shipped:
        profile.enabled = instance.builtin_enabled.get(profile.id, True)
    effective = EffectiveAgentProfiles(
        personal_agents_enabled=access.personalProfiles,
        max_subagents=instance.max_subagents,
        default_profile_id=instance.default_profile_id,
        profiles=[
            *(profile for profile in shipped if access.permits("profiles", profile.id)),
            *(
                resolve_agent_profile(profile, bases[profile.base_profile_id], None)
                for profile in instance.profiles
                if profile.base_profile_id in bases and access.permits("profiles", profile.id)
            ),
        ],
    )
    if personal is not None:
        effective.profiles.extend(
            resolve_agent_profile(profile, bases[profile.base_profile_id], user_id, include_permissions=access.allows("toolRules"))
            for profile in personal.profiles
            if profile.base_profile_id in bases and access.permits("profiles", profile.base_profile_id)
        )
    if include_integrations:
        effective.profiles.extend(await _load_integration_profiles(db, user_id))
    if not access.permits("profiles", effective.default_profile_id):
        effective.default_profile_id = next((p.id for p in effective.profiles if p.enabled), effective.default_profile_id)
    return effective


async def load_agent_profile(
    db: AsyncSession,
    user_id: UUID,
    profile_id: UUID | None,
    *,
    for_update: bool = False,
) -> AgentProfile:
    settings = await load_effective_agent_profiles(
        db, user_id, for_update=for_update, include_integrations=False
    )
    profile_id = profile_id or settings.default_profile_id
    profile = next((item for item in settings.profiles if item.id == profile_id), None)
    if profile is None:
        integration_profiles = await _load_integration_profiles(db, user_id)
        profile = next((item for item in integration_profiles if item.id == profile_id), None)
    if profile is None:
        raise AgentProfileUnavailable
    profile.max_subagents = min(profile.max_subagents, settings.max_subagents)
    return profile


async def load_agent_profile_tools(
    db: AsyncSession,
    user_id: UUID,
    profile_id: UUID | None,
    trust_level: TrustLevel,
    *,
    integrations: IntegrationSettings | None = None,
) -> tuple[ToolSettings, AgentProfile]:
    tools = await load_effective_tools(db, user_id, trust_level)
    profile = await load_agent_profile(db, user_id, profile_id)
    apply_profile_tools(tools, profile)
    apply_integration_permissions(
        tools, integrations if integrations is not None else await load_effective_integrations(db, user_id), profile.id,
        base_profile_id=profile.base_profile_id,
    )
    return tools, profile


def apply_profile_tools(tools: ToolSettings, profile: AgentProfile) -> None:
    from mato_loop_backend.tools.catalog import tool_registry

    if profile._shell_prefixes_configured or profile.shell_prefixes.read or profile.shell_prefixes.write:
        tools.shell_prefixes = profile.shell_prefixes
    for name, available in profile.tool_availability.items():
        tools.tool_availability[name] = tools.tool_availability.get(name, True) and available
    tools._agent_permissions = AgentProfilePermissions(policies={
        key: value for key, value in getattr(profile, f"{tools.trust_level.value}_permissions").policies.items()
        if key in tool_registry.actions_by_capability
    })
    for tool, capability in (("web_search", "network.search"), ("webfetch", "network.fetch")):
        if not tools.tool_availability.get(tool, True):
            tools._agent_permissions.policies[capability] = ToolExecutionPolicy.DISABLED
    tools._agent_profile = profile
    tools._temporary_files_enabled = profile.temporary_files_enabled

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.security import delete_credential, store_credential
from mato_loop_backend.settings import (
    IntegrationInstance,
    IntegrationSettings,
    SettingsStore,
    ToolSettings,
    UserIntegrationSettings,
    UserToolSettings,
)
from mato_loop_backend.settings.effective import personal_integration_tool_settings
from mato_loop_backend.settings.models import IntegrationPermissions

if TYPE_CHECKING:
    from mato_loop_backend.tools.context import ToolContext


class IntegrationSettingsError(RuntimeError):
    def __init__(self, code: str, *, field: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.field = field


IntegrationSettingsDocument = IntegrationSettings | UserIntegrationSettings
ToolSettingsDocument = ToolSettings | UserToolSettings


async def discover_integration_resources(db: AsyncSession, instance: IntegrationInstance) -> tuple:
    """Discover and validate the same resource catalog for settings and consumers."""
    import logging
    import re

    from mato_loop_backend.integrations.bookstack.adapter import BOOKSTACK_CREDENTIAL_KIND
    from mato_loop_backend.integrations.caldav.service import discover_caldav_resources
    from mato_loop_backend.integrations.contracts import IntegrationResource
    from mato_loop_backend.integrations.mcp.adapter import MCP_CREDENTIAL_KIND
    from mato_loop_backend.integrations.registry import integration_adapter
    from mato_loop_backend.security import load_credential, read_credential

    adapter = integration_adapter(instance.integration_type, instance.adapter_type)
    if adapter is None or not adapter.resource_actions:
        raise IntegrationSettingsError("integration.resourcePoliciesUnsupported")
    if instance.integration_type == "calendar" and instance.adapter_type == "caldav":
        return await discover_caldav_resources(db, instance)
    try:
        credential = None
        if adapter.resource_loader is not None and instance.credential_id is not None:
            record = await load_credential(db, instance.credential_id, owner_id=instance.owner_id, populate_existing=True)
            expected_kind = {"bookstack": BOOKSTACK_CREDENTIAL_KIND, "sonobin": MCP_CREDENTIAL_KIND}.get(instance.adapter_type)
            if record is None or expected_kind is not None and record.kind != expected_kind:
                raise ValueError("missing or invalid integration credential")
            credential = read_credential(record)
        resources = await adapter.resources(instance, credential)
        keys = set()
        for resource in resources:
            if (not isinstance(resource, IntegrationResource)
                or not isinstance(resource.key, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,499}", resource.key) is None
                or not isinstance(resource.label, str) or not 1 <= len(resource.label) <= 160
                or resource.label != resource.label.strip()
                or resource.group_key is not None and (not isinstance(resource.group_key, str)
                    or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,499}", resource.group_key) is None)
                or resource.key in keys):
                raise ValueError("invalid integration resource")
            keys.add(resource.key)
        return resources
    except Exception as exc:
        logging.getLogger(__name__).warning("Resource discovery for integration %s failed with %s", instance.id, type(exc).__name__)
        raise IntegrationSettingsError("integration.resourceDiscoveryFailed") from exc


def _clear_integration_policies(instance: IntegrationInstance) -> None:
    instance.permissions = IntegrationPermissions(tool_loading=instance.permissions.tool_loading)
    instance.profile_permissions = {
        profile_id: IntegrationPermissions(available=permissions.available, tool_loading=permissions.tool_loading)
        for profile_id, permissions in instance.profile_permissions.items()
        if permissions.available is not None or permissions.tool_loading is not None
    }


async def _load_integrations(
    db: AsyncSession, owner_id: UUID | None, *, for_update: bool = False,
    expected_instance: IntegrationInstance | None = None,
) -> IntegrationSettingsDocument:
    settings_type = UserIntegrationSettings if owner_id is not None else IntegrationSettings
    settings = await SettingsStore.load(
        db, settings_type, user_id=owner_id,
        for_update=for_update or expected_instance is not None,
    )
    if expected_instance is not None and not any(
        instance.id == expected_instance.id
        and instance.model_dump(mode="json") == expected_instance.model_dump(mode="json")
        for instance in settings.instances
    ):
        raise IntegrationSettingsError("integration.changed")
    for instance in settings.instances:
        instance.owner_id = owner_id
    return settings


async def _load_tools(
    db: AsyncSession, owner_id: UUID | None, *, for_update: bool = False
) -> ToolSettingsDocument:
    if owner_id is None:
        return await SettingsStore.load(db, ToolSettings, for_update=for_update)
    personal = await SettingsStore.load_optional(
        db, UserToolSettings, user_id=owner_id, for_update=for_update
    )
    if personal is not None:
        return personal
    instance = await SettingsStore.load(db, ToolSettings)
    return personal_integration_tool_settings(instance)


async def _save_settings(
    db: AsyncSession,
    settings: IntegrationSettingsDocument | ToolSettingsDocument,
    owner_id: UUID | None,
) -> None:
    await SettingsStore.save(db, settings, user_id=owner_id)


async def remember_resource_labels(
    context: ToolContext, instance: IntegrationInstance, labels: dict[str, str]
) -> None:
    if not labels:
        return
    tools = await _load_tools(context.db, instance.owner_id, for_update=True)
    key = str(instance.id)
    previous = tools.resource_labels.get(key, {})
    merged = {name: value for name, value in previous.items() if name not in labels} | labels
    # shortcut: cap labels at 1,000 per integration; add dedicated storage if larger working sets need names.
    merged = dict(list(merged.items())[-1_000:])
    if merged != previous:
        tools.resource_labels[key] = merged
        await _save_settings(context.db, tools, instance.owner_id)
    context.tool_settings.resource_labels[key] = merged


async def save_with_policy_cleanup(
    db: AsyncSession,
    settings: IntegrationSettingsDocument,
    *,
    owner_id: UUID | None = None,
    clear_policies: UUID | None = None,
    clear_personal_rules: bool = False,
) -> IntegrationSettingsDocument:
    if clear_policies is not None:
        instance = next((item for item in settings.instances if item.id == clear_policies), None)
        if instance is not None:
            _clear_integration_policies(instance)
        tools = await _load_tools(db, owner_id, for_update=True)
        integration_id = str(clear_policies)
        if tools.resource_labels.pop(integration_id, None) is not None:
            await _save_settings(db, tools, owner_id)
        if clear_personal_rules and owner_id is None:
            await _clear_personal_permission_rules(db, clear_policies)
    await _save_settings(db, settings, owner_id)
    await db.commit()
    return settings


async def _clear_personal_permission_rules(db: AsyncSession, integration_id: UUID) -> None:
    for user_id in await SettingsStore.list_user_scopes(db, UserIntegrationSettings):
        personal = await SettingsStore.load(db, UserIntegrationSettings, user_id=user_id, for_update=True)
        if personal.shared_permissions.pop(integration_id, None) is not None:
            await _save_settings(db, personal, user_id)


class CredentialIntegrationService:
    integration_type: str
    adapter_type: str
    credential_kind: str
    _save = staticmethod(save_with_policy_cleanup)

    @classmethod
    def _find(
        cls, settings: IntegrationSettingsDocument, integration_id: UUID,
    ) -> IntegrationInstance | None:
        return next((item for item in settings.instances
                     if item.id == integration_id
                     and item.integration_type == cls.integration_type
                     and item.adapter_type == cls.adapter_type), None)

    @classmethod
    async def _replace_credential(
        cls, db: AsyncSession, instance: IntegrationInstance,
        payload: dict[str, Any], *, owner_id: UUID | None,
    ) -> None:
        previous = instance.credential_id
        credential = await store_credential(
            db, owner_id=owner_id, kind=cls.credential_kind,
            label=instance.name, payload=payload,
        )
        instance.credential_id = credential.id
        if previous is not None:
            await delete_credential(db, previous, owner_id=owner_id)

    @classmethod
    async def _create(
        cls, db: AsyncSession, settings: IntegrationSettingsDocument,
        instance: IntegrationInstance, payload: dict[str, Any], *, owner_id: UUID | None,
    ) -> IntegrationSettingsDocument:
        from mato_loop_backend.integrations.registry import validate_integration

        instance.owner_id = owner_id
        validate_integration(instance)
        await cls._replace_credential(db, instance, payload, owner_id=owner_id)
        settings.instances.append(instance)
        return await cls._save(db, settings, owner_id=owner_id)

    @classmethod
    async def _update(
        cls, db: AsyncSession, settings: IntegrationSettingsDocument,
        instance: IntegrationInstance, *, name: str, config: dict, enabled: bool,
        payload: dict[str, Any] | None, owner_id: UUID | None, connection_changed: bool,
    ) -> IntegrationSettingsDocument:
        from mato_loop_backend.integrations.registry import validate_integration

        instance.name, instance.config, instance.enabled = name, config, enabled
        validate_integration(instance)
        if payload is not None:
            await cls._replace_credential(db, instance, payload, owner_id=owner_id)
        return await cls._save(
            db, settings, owner_id=owner_id,
            clear_policies=instance.id if connection_changed else None,
        )

    @classmethod
    async def delete(
        cls, db: AsyncSession, integration_id: UUID, *, owner_id: UUID | None = None,
    ) -> IntegrationSettingsDocument:
        settings = await _load_integrations(db, owner_id, for_update=True)
        instance = cls._find(settings, integration_id)
        if instance is None:
            raise IntegrationSettingsError("integration.notFound")
        settings.instances = [item for item in settings.instances if item.id != integration_id]
        if instance.credential_id is not None:
            await delete_credential(db, instance.credential_id, owner_id=owner_id)
        return await cls._save(db, settings, owner_id=owner_id, clear_policies=integration_id)

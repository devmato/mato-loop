"""Group ceilings apply before existing owner, instance and tool checks."""

import logging
from collections.abc import Iterable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import false, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.change_events import change_events
from mato_loop_backend.models.account import UserAccount, UserGroup
from mato_loop_backend.models.execution_agent import ExecutionAgent


class GroupAccess(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    personalComputers: StrictBool = False
    integratedComputer: StrictBool = False
    personalProviders: StrictBool = False
    modelDefaults: StrictBool = False
    personalProfiles: StrictBool = False
    sessionTemplates: StrictBool = False
    personas: StrictBool = False
    skills: StrictBool = False
    toolRules: StrictBool = False
    web: StrictBool = False
    personalIntegrations: StrictBool = False
    personalMcp: StrictBool = False
    automations: StrictBool = False
    projects: StrictBool = False
    memory: StrictBool = False
    variables: StrictBool = False
    # None grants all available resources; empty denies all, including future additions.
    providers: tuple[UUID, ...] | None = Field(default=(), max_length=1000)
    profiles: tuple[UUID, ...] | None = Field(default=(), max_length=1000)
    integrations: tuple[UUID, ...] | None = Field(default=(), max_length=1000)

    def allows(self, key: str) -> bool:
        return getattr(self, key, False) is True

    def personal_adapter_allowed(self, adapter_type: str) -> bool:
        return self.personalMcp if adapter_type.startswith("mcp") else self.personalIntegrations

    def permits(self, key: str, resource_id: UUID | str) -> bool:
        if key not in RESOURCE_KEYS:
            return False
        selected = getattr(self, key)
        return selected is None or resource_id in selected or any(str(value) == resource_id for value in selected)


RESOURCE_KEYS = ("providers", "profiles", "integrations")
FULL_ACCESS = GroupAccess.model_validate({
    key: None if key in RESOURCE_KEYS else True for key in GroupAccess.model_fields
})
NO_ACCESS = GroupAccess()


def permitted_owners(permission: str):
    """Apply the group ceiling before paginating or claiming jobs across owners."""
    return select(UserAccount.id).join(UserGroup, UserGroup.id == UserAccount.group_id).where(
        UserAccount.is_active.is_(True),
        UserAccount.is_admin | UserGroup.permissions[permission].as_boolean().is_(True),
    ).correlate(None)


async def group_access_map(db: AsyncSession, user_ids: Iterable[UUID]) -> dict[UUID, GroupAccess]:
    ids = set(user_ids)
    if not ids:
        return {}
    rows = await db.execute(
        select(UserAccount.id, UserGroup.id, UserGroup.permissions)
        .join(UserGroup, UserGroup.id == UserAccount.group_id)
        .where(UserAccount.id.in_(ids), UserAccount.is_active.is_(True))
    )
    result = dict.fromkeys(ids, NO_ACCESS)
    for user_id, group_id, permissions in rows:
        result[user_id] = FULL_ACCESS if group_id == "admin" else GroupAccess.model_validate(permissions)
    return result


async def group_access(db: AsyncSession, user_id: UUID) -> GroupAccess:
    return (await group_access_map(db, [user_id]))[user_id]


async def require_group_permission(db: AsyncSession, user_id: UUID, key: str) -> None:
    if not (await group_access(db, user_id)).allows(key):
        raise ApiError(403, "auth.groupDenied")


def integration_agents(user_id: UUID, access: GroupAccess, *, include_revoked: bool = False):
    # Keep unbinding possible when globally disabled. Group restrictions still hide bindings.
    query = select(ExecutionAgent).where(ExecutionAgent.user_id == user_id)
    if not include_revoked:
        query = query.where(ExecutionAgent.revoked_at.is_(None))
    if access.personalComputers != access.integratedComputer:
        return query.where(ExecutionAgent.integrated.is_(access.integratedComputer))
    return query if access.personalComputers else query.where(false())


async def lock_administration(db: AsyncSession) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('mato-loop-users', 0))"))


async def require_group(db: AsyncSession, group_id: str) -> UserGroup:
    group = await db.get(UserGroup, group_id)
    if group is None:
        raise ApiError(404, "group.notFound")
    return group


async def access_changed(user_ids: set[UUID]) -> None:
    if not user_ids:
        return
    for user_id in user_ids:
        change_events.publish(user_id, {("users", None), ("execution_agents", None)})
    # The policy has committed. A disconnected launcher must not turn a successful save into a failed one.
    from mato_loop_backend.execution.provisioning import reconcile_computer_access

    try:
        await reconcile_computer_access(user_ids)
    except Exception:
        logging.getLogger(__name__).exception("Computer reconciliation after group change failed")

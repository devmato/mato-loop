from __future__ import annotations

from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import (
    FULL_ACCESS,
    GroupAccess,
    access_changed,
    lock_administration,
    require_group,
)
from mato_loop_backend.models.account import GroupChange, UserAccount, UserGroup
from mato_loop_backend.security import require_admin
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.effective import shipped_profiles
from mato_loop_backend.settings.models import (
    AgentProfilesSettings,
    AiProviderSettings,
    IntegrationSettings,
)

router = APIRouter(prefix="/groups")
Admin = Annotated[UserAccount, Depends(require_admin)]
Database = Annotated[AsyncSession, Depends(get_db_session)]


class GroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    permissions: GroupAccess


class GroupUpdateRequest(GroupRequest):
    expected: GroupRequest


def _payload(group: UserGroup) -> dict:
    permissions = FULL_ACCESS if group.id == "admin" else GroupAccess.model_validate(group.permissions)
    return {"id": group.id, "name": group.name, "permissions": permissions.model_dump(mode="json")}


@router.get("")
async def list_groups(_admin: Admin, db: Database) -> dict:
    groups = await db.scalars(select(UserGroup).order_by(UserGroup.id != "admin", UserGroup.id != "user", UserGroup.name))
    providers = await SettingsStore.load(db, AiProviderSettings)
    profiles = await SettingsStore.load(db, AgentProfilesSettings)
    integrations = await SettingsStore.load(db, IntegrationSettings)
    resources = {
        "providers": providers.providers,
        "profiles": [*shipped_profiles(), *profiles.profiles],
        "integrations": integrations.instances,
    }
    return {
        "groups": [_payload(group) for group in groups],
        "resources": {key: [{"id": str(item.id), "name": item.name} for item in items] for key, items in resources.items()},
    }


async def _save(db: AsyncSession, admin: UserAccount, payload: GroupRequest, group_id: str | None) -> dict:
    await lock_administration(db)
    group = await require_group(db, group_id) if group_id else UserGroup(id=str(uuid4()))
    if group_id == "admin" or (group_id == "user" and group.name != payload.name):
        raise ApiError(409, "group.protected")
    before = _payload(group) if group_id else None
    if isinstance(payload, GroupUpdateRequest) and before != {"id": group_id, **payload.expected.model_dump(mode="json")}:
        raise ApiError(409, "group.changed")
    if await db.scalar(select(UserGroup.id).where(
        UserGroup.id != group.id, func.lower(UserGroup.name) == func.lower(payload.name),
    )):
        raise ApiError(409, "group.nameExists", field="name")
    group.name = payload.name
    group.permissions = payload.permissions.model_dump(mode="json")
    after = _payload(group)
    if before != after:
        db.add(group)
        db.add(GroupChange(actor_id=admin.id, group_id=group.id, changes={"before": before, "after": after}))
        affected = set()
        if before and before["permissions"] != after["permissions"]:
            affected = set(await db.scalars(select(UserAccount.id).where(UserAccount.group_id == group.id)))
        await db.commit()
        await access_changed(affected)
    return after


@router.post("", status_code=201)
async def create_group(payload: GroupRequest, admin: Admin, db: Database) -> dict:
    return await _save(db, admin, payload, None)


@router.put("/{group_id}")
async def update_group(group_id: str, payload: GroupUpdateRequest, admin: Admin, db: Database) -> dict:
    return await _save(db, admin, payload, group_id)


@router.delete("/{group_id}", status_code=204)
async def delete_group(group_id: str, admin: Admin, db: Database) -> None:
    await lock_administration(db)
    if group_id in {"admin", "user"}:
        raise ApiError(409, "group.protected")
    group = await require_group(db, group_id)
    if await db.scalar(select(UserAccount.id).where(UserAccount.group_id == group_id).limit(1)):
        raise ApiError(409, "group.notEmpty")
    db.add(GroupChange(actor_id=admin.id, group_id=group_id, changes={"before": _payload(group), "after": None}))
    await db.delete(group)
    await db.commit()

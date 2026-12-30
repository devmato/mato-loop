from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, get_args
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.group_access import group_access, require_group_permission
from mato_loop_backend.models import Credential, UserAccount
from mato_loop_backend.security import read_credential, store_credential

PERSONAL_VARIABLE_KIND = "personal_variable"
PERSONAL_VARIABLE_LIMIT = 100
PERSONAL_VARIABLE_VALUE_MAX_BYTES = 64 * 1024
PERSONAL_VARIABLE_DESCRIPTION_MAX_LENGTH = 500
PERSONAL_VARIABLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,119}$")
SecretAutomaticAccess = Literal["disabled", "private_models", "all_models"]


def secret_automatic_access(variable: Credential) -> SecretAutomaticAccess:
    value = variable.metadata_json.get("automatic_access")
    return value if value in get_args(SecretAutomaticAccess) else "disabled"


@dataclass(frozen=True, slots=True)
class PersonalVariableError(RuntimeError):
    code: str
    field: str | None = None


def validate_personal_variable_value(value: str) -> str:
    if "\0" in value or len(value.encode()) > PERSONAL_VARIABLE_VALUE_MAX_BYTES:
        raise PersonalVariableError("personalVariable.valueInvalid", "value")
    return value


def normalize_personal_variable_description(value: str | None) -> str | None:
    if value is None or not (value := value.strip()):
        return None
    if "\0" in value or len(value) > PERSONAL_VARIABLE_DESCRIPTION_MAX_LENGTH:
        raise PersonalVariableError("personalVariable.descriptionInvalid", "description")
    return value


async def _lock_owner(db: AsyncSession, owner_id: UUID) -> None:
    await db.scalar(
        select(UserAccount.id).where(UserAccount.id == owner_id).with_for_update()
    )
    # Protected questions can outlive the permission under which they were asked.
    await require_group_permission(db, owner_id, "variables")


async def list_personal_variables(
    db: AsyncSession, owner_id: UUID
) -> list[Credential]:
    return list(
        (
            await db.scalars(
                select(Credential)
                .where(
                    Credential.user_id == owner_id,
                    Credential.kind == PERSONAL_VARIABLE_KIND,
                )
                .order_by(func.lower(Credential.label), Credential.id)
            )
        ).all()
    )


async def get_personal_variable(
    db: AsyncSession,
    owner_id: UUID,
    variable_id: UUID,
    *,
    for_update: bool = False,
    populate_existing: bool = False,
) -> Credential | None:
    # Existing references (including agent maintenance and MCP) must not bypass revocation.
    if not (await group_access(db, owner_id)).allows("variables"):
        return None
    statement = select(Credential).where(
        Credential.id == variable_id,
        Credential.user_id == owner_id,
        Credential.kind == PERSONAL_VARIABLE_KIND,
    )
    if for_update:
        statement = statement.with_for_update()
    if populate_existing or for_update:
        statement = statement.execution_options(populate_existing=True)
    return await db.scalar(statement)


async def get_personal_variable_by_name(
    db: AsyncSession, owner_id: UUID, name: str
) -> Credential | None:
    return await db.scalar(
        select(Credential).where(
            Credential.user_id == owner_id,
            Credential.kind == PERSONAL_VARIABLE_KIND,
            func.lower(Credential.label) == name.lower(),
        )
    )


def personal_variable_value(variable: Credential) -> str:
    value = read_credential(variable).get("value")
    if not isinstance(value, str):
        raise PersonalVariableError("personalVariable.valueInvalid")
    return value


def personal_variable_payload(variable: Credential, *, include_access: bool = False) -> dict[str, object]:
    secret = variable.metadata_json.get("secret") is True
    description = variable.metadata_json.get("description")
    result: dict[str, object] = {
        "id": str(variable.id),
        "name": variable.label,
        "description": description if isinstance(description, str) else None,
        "secret": secret,
    }
    if not secret:
        result["value"] = personal_variable_value(variable)
    if include_access:
        result["automatic_access"] = secret_automatic_access(variable)
    return result


async def create_personal_variable(
    db: AsyncSession,
    owner_id: UUID,
    *,
    name: str,
    value: str,
    secret: bool,
    description: str | None = None,
    automatic_access: SecretAutomaticAccess | None = None,
) -> Credential:
    validate_personal_variable_value(value)
    description = normalize_personal_variable_description(description)
    await _lock_owner(db, owner_id)
    if await get_personal_variable_by_name(db, owner_id, name) is not None:
        raise PersonalVariableError("personalVariable.duplicate", "name")
    count = await db.scalar(
        select(func.count()).select_from(Credential).where(
            Credential.user_id == owner_id,
            Credential.kind == PERSONAL_VARIABLE_KIND,
        )
    )
    if (count or 0) >= PERSONAL_VARIABLE_LIMIT:
        raise PersonalVariableError("personalVariable.limitReached")
    return await store_credential(
        db,
        owner_id=owner_id,
        kind=PERSONAL_VARIABLE_KIND,
        label=name,
        payload={"value": value},
        metadata=_variable_metadata(secret, description, automatic_access or "disabled"),
    )


def _variable_metadata(secret: bool, description: str | None, automatic_access: SecretAutomaticAccess) -> dict[str, object]:
    metadata: dict[str, object] = {"secret": secret}
    if description:
        metadata["description"] = description
    if automatic_access != "disabled":
        metadata["automatic_access"] = automatic_access
    return metadata


async def update_personal_variable(
    db: AsyncSession,
    owner_id: UUID,
    variable_id: UUID,
    *,
    name: str,
    value: str | None,
    secret: bool,
    description: str | None = None,
    automatic_access: SecretAutomaticAccess | None = None,
) -> Credential:
    if value is not None:
        validate_personal_variable_value(value)
    description = normalize_personal_variable_description(description)
    await _lock_owner(db, owner_id)
    variable = await get_personal_variable(db, owner_id, variable_id, for_update=True)
    if variable is None:
        raise PersonalVariableError("personalVariable.notFound")
    duplicate = await get_personal_variable_by_name(db, owner_id, name)
    if duplicate is not None and duplicate.id != variable.id:
        raise PersonalVariableError("personalVariable.duplicate", "name")
    was_secret = variable.metadata_json.get("secret") is True
    if automatic_access is None:
        automatic_access = secret_automatic_access(variable)
    metadata = _variable_metadata(secret, description, automatic_access)
    if value is None:
        if was_secret and not secret:
            raise PersonalVariableError("personalVariable.valueRequired", "value")
        variable.label = name
        variable.metadata_json = metadata
        await db.flush()
        return variable
    return await store_credential(
        db,
        owner_id=owner_id,
        kind=PERSONAL_VARIABLE_KIND,
        label=name,
        payload={"value": value},
        metadata=metadata,
        credential=variable,
    )

import secrets
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import relay
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.changes import record_change
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import Credential
from mato_loop_backend.public_url import normalize_public_base_url
from mato_loop_backend.security import (
    CredentialCipher,
    read_credential,
    require_admin,
    store_credential,
)

router = APIRouter(prefix="/relay", dependencies=[Depends(require_admin)])
Database = Annotated[AsyncSession, Depends(get_db_session)]


class PairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publicUrl: str = Field(max_length=2083)
    code: SecretStr = Field(min_length=1, max_length=512)


class TeamsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    appId: UUID
    tenantId: UUID
    clientSecret: SecretStr | None = Field(default=None, min_length=1, max_length=4096)
    relayToken: SecretStr | None = Field(default=None, min_length=43, max_length=1024)


class ConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    oauthEnabled: bool
    webhooksEnabled: bool
    teams: TeamsConfig | None


def status(item: Credential | None) -> dict:
    metadata = item.metadata_json if item else {}
    return {
        "paired": item is not None, "publicUrl": metadata.get("publicUrl"),
        "version": metadata.get("version"), "teams": metadata.get("teams"),
        "oauthEnabled": metadata.get("oauthEnabled", False),
        "webhooksEnabled": metadata.get("webhooksEnabled", False),
    }


async def require_relay(db: AsyncSession) -> Credential:
    await relay.lock_configuration(db)
    item = await relay.connection(db)
    if item is None:
        raise ApiError(409, "relay.disabled")
    return item


@router.get("")
async def relay_status(db: Database):
    return status(await relay.connection(db))


@router.post("/pair")
async def pair(payload: PairRequest, db: Database):
    try:
        origin = normalize_public_base_url(payload.publicUrl)
    except ValueError:
        origin = None
    if not origin or not origin.startswith("https://"):
        raise ApiError(422, "validation.invalidUrl", field="publicUrl")
    await relay.lock_configuration(db)
    if await relay.connection(db) is not None:
        raise ApiError(409, "relay.alreadyPaired")
    code = payload.code.get_secret_value().strip()
    # A retry after a lost response must prove possession of the same instance key.
    token = CredentialCipher().derive_key(f"relay-pair-v1\0{origin}\0{code}".encode()).hex()
    version = await relay.exchange(origin, "POST", "pair", body={"code": code, "token": token})
    item = await store_credential(
        db, owner_id=None, kind=relay.MANAGEMENT, label="MatoLoop Relay", payload={"token": token},
        metadata={"publicUrl": origin, "version": version, "oauthEnabled": False,
                  "webhooksEnabled": False, "teams": None, "routes": []},
    )
    result = status(item)
    await db.commit()
    return result


@router.put("/config")
async def configure(payload: ConfigRequest, db: Database):
    item = await require_relay(db)
    access = read_credential(item)
    teams = payload.teams
    identity = None
    if teams:
        identity = {"appId": str(teams.appId), "tenantId": str(teams.tenantId)}
        previous = access.get("teams", {}) if identity == item.metadata_json["teams"] else {}
        client_secret = teams.clientSecret.get_secret_value() if teams.clientSecret else previous.get("clientSecret")
        if not client_secret:
            raise ApiError(422, "validation.required", field="clientSecret")
        token = (
            teams.relayToken.get_secret_value() if teams.relayToken
            else previous.get("relayToken") or secrets.token_urlsafe(32)
        )
        await relay.configure_managed_channel(db, item, teams.appId, teams.tenantId)
        access["teams"] = {"clientSecret": client_secret, "relayToken": token}
    else:
        await relay.remove_managed_channel(db, item)
        access.pop("teams", None)
    if payload.webhooksEnabled != item.metadata_json.get("webhooksEnabled", False):
        owners = relay.paired_hooks(item.id).with_only_columns(Credential.user_id).distinct()
        for owner in await db.scalars(owners):
            record_change(db, owner, "automations")
    await store_credential(
        db, credential=item, owner_id=None, kind=item.kind, label=item.label, payload=access,
        metadata={**item.metadata_json, "oauthEnabled": payload.oauthEnabled,
                  "webhooksEnabled": payload.webhooksEnabled, "teams": identity},
    )
    await relay.sync(db, item, force=True)
    result = status(item)
    await db.commit()
    return result


@router.post("/test")
async def test_relay(db: Database):
    item = await require_relay(db)
    version = await relay.exchange(item.metadata_json["publicUrl"], "GET", "status",
                                   token=read_credential(item)["token"])
    item.metadata_json = {**item.metadata_json, "version": version}
    await relay.sync(db, item, force=True)
    result = status(item)
    await db.commit()
    return result


@router.delete("/pair")
async def unpair(db: Database, localOnly: bool = False):
    item = await require_relay(db)
    if not localOnly:
        await relay.exchange(item.metadata_json["publicUrl"], "DELETE", "pair",
                             token=read_credential(item)["token"])
    await relay.remove_managed_channel(db, item)
    for hook in await db.scalars(relay.paired_hooks(item.id)):
        record_change(db, hook.user_id, "automations")
        await db.delete(hook)
    await db.delete(item)
    await db.commit()
    return status(None)

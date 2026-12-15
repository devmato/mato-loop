import logging
import re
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

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/relay", dependencies=[Depends(require_admin)])
Database = Annotated[AsyncSession, Depends(get_db_session)]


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


class PairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publicUrl: str = Field(max_length=2083)
    code: SecretStr = Field(min_length=1, max_length=512)
    config: ConfigRequest | None = None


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
    # Accept a pasted or hand-typed short code. Legacy long codes are case-sensitive.
    terminal = re.fullmatch(r"[a-zA-Z0-9]{4}(?:[- ]?[a-zA-Z0-9]{4}){2}", code)
    if terminal:
        raw = code.replace("-", "").replace(" ", "").upper()
        code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
    # A retry after a lost response must prove possession of the same instance key.
    token = CredentialCipher().derive_key(f"relay-pair-v1\0{origin}\0{code}".encode()).hex()
    # Validate the local settings before consuming the one-time code.
    config = payload.config or ConfigRequest(oauthEnabled=False, webhooksEnabled=False, teams=None)
    if config.oauthEnabled and not await relay.browser_origin(db):
        raise ApiError(409, "relay.httpsRequired")
    item = await stage_configuration(db, config, {"token": token}, {"publicUrl": origin, "routes": []})
    await relay.exchange(origin, "POST", "pair", body={"code": code, "token": token})
    result = await test_and_sync(db, item)
    if terminal:
        # A lost terminal acknowledgement must not undo or misreport a committed pairing.
        try:
            await relay.exchange(origin, "PUT", "pair/confirm", token=token)
        except ApiError:
            logger.warning("Could not acknowledge the committed pairing to the relay console")
    return result


async def stage_configuration(
    db: AsyncSession, payload: ConfigRequest, access: dict, metadata: dict, item: Credential | None = None,
) -> Credential:
    teams = payload.teams
    identity = None
    if teams:
        identity = {"appId": str(teams.appId), "tenantId": str(teams.tenantId)}
        previous = access.get("teams", {}) if identity == metadata.get("teams") else {}
        client_secret = teams.clientSecret.get_secret_value() if teams.clientSecret else previous.get("clientSecret")
        if not client_secret:
            raise ApiError(422, "validation.required", field="clientSecret")
        token = (
            teams.relayToken.get_secret_value() if teams.relayToken
            else previous.get("relayToken") or secrets.token_urlsafe(32)
        )
        access["teams"] = {"clientSecret": client_secret, "relayToken": token}
    elif item is not None:
        await relay.remove_managed_channel(db, item)
        access.pop("teams", None)
    if item is not None and payload.webhooksEnabled != metadata.get("webhooksEnabled", False):
        owners = relay.paired_hooks(item.id).with_only_columns(Credential.user_id).distinct()
        for owner in await db.scalars(owners):
            record_change(db, owner, "automations")
    saved = await store_credential(
        db, credential=item, owner_id=None, kind=relay.MANAGEMENT, label="MatoLoop Relay", payload=access,
        metadata={**metadata, "oauthEnabled": payload.oauthEnabled,
                  "webhooksEnabled": payload.webhooksEnabled, "teams": identity},
    )
    if teams:
        await relay.configure_managed_channel(db, saved, teams.appId, teams.tenantId)
    return saved


@router.put("/config")
async def configure(payload: ConfigRequest, db: Database):
    item = await require_relay(db)
    await stage_configuration(db, payload, read_credential(item), item.metadata_json, item)
    return await sync_and_commit(db, item)


@router.post("/test")
async def test_relay(db: Database):
    return await test_and_sync(db, await require_relay(db))


async def test_and_sync(db: AsyncSession, item: Credential):
    version = await relay.exchange(item.metadata_json["publicUrl"], "GET", "status",
                                   token=read_credential(item)["token"])
    item.metadata_json = {**item.metadata_json, "version": version}
    return await sync_and_commit(db, item)


async def sync_and_commit(db: AsyncSession, item: Credential):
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

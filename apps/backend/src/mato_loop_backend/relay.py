"""Manage one outbound relay connection. Only the local database owns desired state."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, with_expression

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.integrations.mcp.oauth import CALLBACK_PATH
from mato_loop_backend.messaging.policy import lock_channel_provider
from mato_loop_backend.models import Automation, Credential, MessagingEndpoint
from mato_loop_backend.public_url import normalize_public_base_url
from mato_loop_backend.security import read_credential, scoped_credentials
from mato_loop_backend.settings import GeneralSettings, SettingsStore
from mato_loop_backend.settings.models import TeamsChannelSettings

MANAGEMENT = "relay.management"
HOOK = "automation.webhook"


class RemoteStatus(BaseModel):
    publicUrl: str = Field(max_length=2083)
    version: str = Field(min_length=1, max_length=128)


async def lock_configuration(db: AsyncSession) -> None:
    # A config PUT replaces *all* routes; serialize updates across automation owners.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('matoloop-relay', 0))"))


async def connection(db: AsyncSession) -> Credential | None:
    return await db.scalar(scoped_credentials(None).where(Credential.kind == MANAGEMENT))


async def transfer_bindings(db: AsyncSession, settings: TeamsChannelSettings, *, pause: bool) -> None:
    # A disabled channel must reject in-flight requests. Park bindings under their exact
    # relay identity and issue a fresh revision on resume, without cancelling queued work.
    paused = f"paused:{settings.relay_url}:{settings.app_id}:{settings.tenant_id}"
    endpoints = await db.scalars(
        select(MessagingEndpoint)
        .where(
            MessagingEndpoint.provider == "teams",
            MessagingEndpoint.deleted_at.is_(None),
            or_(
                MessagingEndpoint.paired_chat_id.is_not(None),
                MessagingEndpoint.pairing_expires_at > datetime.now(UTC),
            ),
        )
        .with_for_update()
    )
    for endpoint in endpoints:
        state = endpoint.channel_state or {}
        if pause:
            if endpoint.paired_chat_id and state.get("revision") != settings.revision:
                continue  # Never revive a stale binding.
        elif state.get("revision") != paused:
            raise ApiError(409, "http.conflict")
        endpoint.channel_state = {**state, "revision": paused if pause else settings.revision}


async def configure_managed_channel(
    db: AsyncSession, pair: Credential, app_id: UUID, tenant_id: UUID,
) -> None:
    await lock_channel_provider(db, "teams")
    settings = await SettingsStore.load(db, TeamsChannelSettings, for_update=True)
    if settings.credential_id not in (None, pair.id):
        raise ApiError(409, "http.conflict")
    url = pair.metadata_json["publicUrl"]
    same = (settings.relay_url, settings.app_id, settings.tenant_id) == (url, app_id, tenant_id)
    settings.relay_url, settings.app_id, settings.tenant_id = url, app_id, tenant_id
    if not same or not settings.revision:
        settings.revision = str(uuid4())
        await transfer_bindings(db, settings, pause=False)
    settings.credential_id = pair.id
    await SettingsStore.save(db, settings)


async def remove_managed_channel(db: AsyncSession, pair: Credential) -> None:
    if not pair.metadata_json.get("teams"):
        return
    await lock_channel_provider(db, "teams")
    settings = await SettingsStore.load(db, TeamsChannelSettings, for_update=True)
    if settings.credential_id != pair.id:
        return
    await transfer_bindings(db, settings, pause=True)
    await SettingsStore.save(db, TeamsChannelSettings(streaming_enabled=settings.streaming_enabled))


async def managed_metadata_url(db: AsyncSession, redirect_uri: str) -> str | None:
    item = await connection(db)
    if isinstance(item, Credential) and item.metadata_json.get("oauthEnabled"):
        if item.metadata_json.get("callbackUrl") != redirect_uri:
            raise ApiError(409, "mcp.callbackUrlInvalid")
        return item.metadata_json["publicUrl"] + "/mcp/oauth/client-metadata"
    return get_runtime_config().mcp_oauth_client_metadata_url


async def browser_origin(db: AsyncSession) -> str | None:
    settings = await SettingsStore.load(db, GeneralSettings)
    # Never publish an origin supplied in an incoming Host header.
    origin = normalize_public_base_url(settings.public_base_url or get_runtime_config().public_base_url)
    return origin if origin and origin.startswith("https://") else None


async def exchange(origin: str, method: str, path: str, *, token=None, body=None) -> str | None:
    """Use a fixed management path, verified HTTPS, no redirects and bounded responses."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(trust_env=False, timeout=10) as client:
            async with client.stream(method, origin + "/manage/v1/" + path,
                                     headers=headers, json=body) as response:
                response.raise_for_status()
                if method in {"PUT", "DELETE"}:
                    return None
                data = bytearray()
                async for part in response.aiter_bytes(chunk_size=4096):
                    data.extend(part)
                    if len(data) > 16384:
                        raise ValueError("Oversized relay response")
                result = RemoteStatus.model_validate_json(data)
                if normalize_public_base_url(result.publicUrl) != origin:
                    raise ValueError("Mismatched relay origin")
                return result.version
    except (ValueError, httpx.HTTPError, TimeoutError, httpx.InvalidURL):
        raise ApiError(502, "relay.pairingFailed" if method == "POST" else "relay.unavailable") from None


def webhook_credentials():
    return select(Credential).where(Credential.kind == HOOK, Credential.user_id.is_not(None))


def paired_hooks(pair_id: UUID):
    return webhook_credentials().where(
        Credential.metadata_json["source"].astext == "relay",
        Credential.metadata_json["pair"].astext == str(pair_id),
    )


def webhook_state():
    """Include effective webhook state in automation reads without exposing credentials."""
    paired = aliased(Credential)
    active_pair = select(paired.id).where(
        paired.kind == MANAGEMENT, paired.user_id.is_(None),
        paired.metadata_json["webhooksEnabled"].as_boolean(),
        paired.id.cast(Credential.label.type) == Credential.metadata_json["pair"].astext,
    ).correlate(Credential).exists()
    managed = select(Credential.id).where(
        Credential.kind == HOOK, Credential.user_id == Automation.user_id,
        Credential.label == Automation.id.cast(Credential.label.type),
        (Credential.metadata_json["source"].astext == "local") | active_pair,
    ).correlate(Automation).exists()
    return with_expression(Automation.webhook_enabled, managed)


async def hook_for(db: AsyncSession, owner: UUID, automation_id: UUID) -> Credential | None:
    return await db.scalar(webhook_credentials().where(
        Credential.user_id == owner, Credential.label == str(automation_id),
    ))


async def sync(db: AsyncSession, item: Credential, *, force: bool = False) -> None:
    """Reconcile metadata and live routes. Skip sending unchanged snapshots on maintenance."""
    metadata = dict(item.metadata_json)
    origin = await browser_origin(db)
    if metadata["oauthEnabled"] and not origin:
        raise ApiError(409, "relay.httpsRequired")
    callback = origin + CALLBACK_PATH if metadata["oauthEnabled"] else None
    hooks = []
    if metadata["webhooksEnabled"]:
        hooks = (await db.scalars(paired_hooks(item.id).order_by(Credential.id))).all()
    routes = [hook.metadata_json["route"] for hook in hooks]
    if (not force and callback == metadata.get("callbackUrl") and routes == metadata.get("routes")
            and (not metadata["teams"] or origin == metadata.get("teamsOrigin"))):
        return
    access = read_credential(item)
    teams = None
    if metadata["teams"]:
        teams = {**metadata["teams"], **access["teams"], "matoloopUrl": origin}
    snapshot = {
        "callbackUrl": callback,
        "teams": teams,
        "webhooksEnabled": metadata["webhooksEnabled"],
        "routes": [
            {"route": hook.metadata_json["route"], "auth": hook.metadata_json["auth"],
             "secret": read_credential(hook)["key"]} for hook in hooks
        ],
    }
    await exchange(metadata["publicUrl"], "PUT", "config", token=access["token"], body=snapshot)
    item.metadata_json = {**metadata, "callbackUrl": callback, "routes": routes, "teamsOrigin": origin}


async def reconcile() -> None:
    # Automations may disappear via session or project cascade, not just explicit deletion.
    async with AsyncSessionFactory() as db:
        await lock_configuration(db)
        orphaned = (await db.scalars(webhook_credentials().where(~select(Automation.id).where(
            Automation.id.cast(Credential.label.type) == Credential.label,
            Automation.user_id == Credential.user_id,
        ).exists()))).all()
        for hook in orphaned:
            await db.delete(hook)
        await db.flush()
        item = await connection(db)
        if item is not None:
            await sync(db, item)
        await db.commit()

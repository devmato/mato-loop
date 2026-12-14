"""Owner-only webhook setup. Signing material is returned only on creation or rotation."""

import json
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from matoloop_relay_protocol.webhooks import parse_payload
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import relay
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.automations import AutomationError, AutomationService
from mato_loop_backend.db.changes import record_change
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import Automation, AutomationRun, ChatSession, Credential, UserAccount
from mato_loop_backend.public_url import resolve_public_base_url
from mato_loop_backend.security import read_credential, require_user, store_credential
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.settings import GeneralSettings, SettingsStore
from mato_loop_backend.webhook_events import matches

router = APIRouter(prefix="/automations/{automation_id}/webhook")
Database = Annotated[AsyncSession, Depends(get_db_session)]
Owner = Annotated[UserAccount, Depends(require_user)]
FilterText = Annotated[str, StringConstraints(max_length=256, pattern=r"^[^\x00]*$")]


class WebhookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["local", "relay"]
    auth: Literal["hmac", "bearer"]
    action: Literal["agent", "notify"]
    match: dict[FilterText, FilterText] = Field(default_factory=dict, max_length=16)
    rotate: bool = False


async def owned(db: AsyncSession, user: UserAccount, automation_id: UUID, *, edit=False):
    if edit:
        await relay.lock_configuration(db)
    try:
        item = await AutomationService.owned(db, automation_id, user.id, for_update=edit)
    except AutomationError as exc:
        raise ApiError(404, exc.code) from None
    if edit:
        session = await db.get(ChatSession, item.execution_session_id)
        if not session or session.user_id != user.id:
            raise ApiError(404, "automation.sessionNotFound")
        if blocked := await session_work_blocked(db, session):
            raise ApiError(409, blocked)
    return item, await relay.hook_for(db, user.id, automation_id)


async def view(db: AsyncSession, item: Automation, hook: Credential | None, request: Request):
    result = None
    if hook:
        fields = hook.metadata_json
        if fields["source"] == "relay":
            base = fields["origin"]
        else:
            settings = await SettingsStore.load(db, GeneralSettings)
            origin, _ = resolve_public_base_url(settings.public_base_url, request)
            base = origin + "/api"
        result = {key: fields[key] for key in ("auth", "action", "source", "match")}
        result["url"] = f"{base}/webhooks/{fields['route']}"
    rows = await db.execute(select(AutomationRun.id, AutomationRun.status, AutomationRun.created_at)
                            .where(AutomationRun.automation_id == item.id, AutomationRun.trigger == "webhook")
                            .order_by(AutomationRun.created_at.desc()).limit(20))
    return {"hook": result, "history": [
        {"id": row.id, "status": row.status, "createdAt": row.created_at} for row in rows
    ]}


@router.get("")
async def get_hook(automation_id: UUID, db: Database, user: Owner, request: Request):
    item, hook = await owned(db, user, automation_id)
    return await view(db, item, hook, request)


@router.put("")
async def put_hook(automation_id: UUID, payload: WebhookRequest, db: Database, user: Owner,
                   request: Request, response: Response):
    item, hook = await owned(db, user, automation_id, edit=True)
    old = hook.metadata_json if hook else {}
    fields = payload.model_dump(exclude={"rotate"})
    remote = None
    if payload.source == "relay" or old.get("source") == "relay":
        remote = await relay.connection(db)
    if payload.source == "relay":
        if remote is None or not remote.metadata_json["webhooksEnabled"]:
            raise ApiError(409, "relay.disabled")
        fields.update(pair=str(remote.id), origin=remote.metadata_json["publicUrl"])
    rotate = payload.rotate or not hook or any(old.get(k) != fields.get(k) for k in ("source", "auth", "pair"))
    fields["route"] = f"hook-{uuid4().hex}" if rotate else old["route"]
    key = secrets.token_urlsafe(32) if rotate else read_credential(hook)["key"]
    saved = await store_credential(
        db, credential=hook, kind=relay.HOOK, owner_id=user.id, label=str(item.id),
        payload={"key": key}, metadata=fields,
    )
    if remote:
        await relay.sync(db, remote)
    result = await view(db, item, saved, request)
    record_change(db, user.id, "automations")
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    if rotate:
        result["secret"] = key
    return result


@router.delete("")
async def remove_hook(automation_id: UUID, db: Database, user: Owner, request: Request):
    item, hook = await owned(db, user, automation_id, edit=True)
    if hook:
        await db.delete(hook)
        await db.flush()
        if hook.metadata_json["source"] == "relay" and (remote := await relay.connection(db)):
            await relay.sync(db, remote)
        record_change(db, user.id, "automations")
    result = await view(db, item, None, request)
    await db.commit()
    return result


class WebhookTest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payload: dict


@router.post("/test")
async def test_hook(automation_id: UUID, sample: WebhookTest, db: Database, user: Owner, request: Request):
    item, hook = await owned(db, user, automation_id)
    if not hook:
        raise ApiError(404, "http.notFound")
    try:
        parse_payload(json.dumps(sample.payload, ensure_ascii=False, separators=(",", ":")).encode())
    except (ValueError, RecursionError):
        raise ApiError(422, "validation.invalid", field="payload") from None
    matched = matches(sample.payload, hook.metadata_json["match"])
    return {**await view(db, item, hook, request), "test": {"matched": matched}}

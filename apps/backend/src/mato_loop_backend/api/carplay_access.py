"""Shared CarPlay authorization for HTTP and the live voice socket."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.assistant import AssistantSettings
from mato_loop_backend.db.session import AsyncSessionFactory, get_db_session
from mato_loop_backend.models import Credential, LoginSession, UserAccount
from mato_loop_backend.security import hash_token, read_credential
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.voice.service import owned_chat, voice_coordinator

DB = Annotated[AsyncSession, Depends(get_db_session)]
KIND = "ios.carplay.v1"
LIFETIME = timedelta(days=7)


@dataclass(frozen=True)
class Grant:
    record: Credential
    user: UserAccount
    session_id: UUID

    @property
    def navigation(self) -> bool:
        return self.record.metadata_json.get("navigation") is True


async def require_grant(db: DB, authorization: Annotated[str | None, Header()] = None) -> Grant:
    invalid = ApiError(401, "auth.sessionExpired")
    if not authorization or not authorization.startswith("CarPlay "):
        raise invalid
    identifier, _, proof = authorization[8:].partition(".")
    try:
        record_id = UUID(identifier)
    except ValueError:
        raise invalid from None
    if len(proof) != 43:
        raise invalid
    record = await db.get(Credential, record_id)
    now = datetime.now(UTC)
    if (not record or record.kind != KIND or record.created_at + LIFETIME <= now
            or not secrets.compare_digest(read_credential(record)["digest"], hash_token(proof))):
        raise invalid
    login = await db.get(LoginSession, UUID(record.metadata_json["loginId"]))
    if not login or login.scope != "browser" or login.user_id != record.user_id or login.expires_at <= now:
        raise invalid
    user = await db.get(UserAccount, login.user_id)
    if not user or not user.is_active:
        raise invalid
    return Grant(record, user, UUID(record.metadata_json["sessionId"]))


async def require_personal(grant: Annotated[Grant, Depends(require_grant)], db: DB) -> Grant:
    settings = await SettingsStore.load(db, AssistantSettings, user_id=grant.user.id)
    if settings.session_id != grant.session_id:
        raise ApiError(401, "auth.sessionExpired")
    return grant


async def voice_login(websocket: WebSocket, session_id: UUID, connection_id: UUID) -> UUID | None:
    """Revalidate the exact grant on attach and on every subsequent socket auth check."""
    host = websocket.headers.get("host")
    if (not host or websocket.headers.get("origin", "").casefold() != f"https://{host}".casefold()
            or "cookie" in websocket.headers or len(websocket.headers.getlist("authorization")) != 1):
        return None
    async with AsyncSessionFactory() as db:
        try:
            grant = await require_personal(await require_grant(db, websocket.headers.get("authorization")), db)
        except ApiError:
            return None
        if grant.session_id != session_id or grant.record.metadata_json.get("connectionId") != str(connection_id):
            return None
        live = voice_coordinator.live.get(connection_id)
        if (not live or not live.carplay or live.user_id != grant.user.id
                or live.carplay_navigation != grant.navigation):
            return None
        # A switched target is legal only on the already authenticated socket.
        if live.session_id != session_id:
            if not grant.navigation or not live.browser_attached:
                return None
            try:
                target = await owned_chat(db, live.session_id, grant.user.id)
            except SessionServiceError:
                return None
            if target.parent_session_id is not None or target.user_id != grant.user.id:
                return None
        return grant.user.id

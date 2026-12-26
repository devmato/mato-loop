"""Device opt-in for the regular voice assistant on CarPlay."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.assistant_errors import assistant_api_error
from mato_loop_backend.api.carplay_access import Grant, require_grant, require_personal
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.assistant import ensure_personal_chat
from mato_loop_backend.auth.carplay import KIND, LIFETIME
from mato_loop_backend.auth.sessions import require_login_session
from mato_loop_backend.automations import AutomationError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import Credential, LoginSession, UserAccount
from mato_loop_backend.privacy import PseudonymizationError
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.security import hash_token, store_credential
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.voice.service import voice_coordinator

DB = Annotated[AsyncSession, Depends(get_db_session)]


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/carplay", dependencies=[Depends(_private)])


class OptIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: Literal[True]
    scope: Literal['voice']


class Access(BaseModel):
    token: str = Field(repr=False)
    expiresAt: int
    scope: Literal['voice'] = 'voice'


@router.post("/access")
async def enable(_body: OptIn, login: Annotated[LoginSession, Depends(require_login_session)], db: DB) -> Access:
    user = await db.get(UserAccount, login.user_id, with_for_update=True)
    if not user or not user.is_active:
        raise ApiError(401, "auth.accountDisabled")
    try:
        session = await ensure_personal_chat(db, user.id)
    except (AutomationError, SessionServiceError) as exc:
        raise assistant_api_error(exc) from exc

    # Rotate only this login's grant and collect expired grants for this account.
    now = datetime.now(UTC)
    await db.execute(delete(Credential).where(
        Credential.user_id == user.id, Credential.kind.in_((KIND, 'ios.carplay.v1')),
        or_(Credential.metadata_json["loginId"].astext == str(login.id),
            Credential.created_at <= now - LIFETIME),
    ))
    proof = secrets.token_urlsafe(32)
    record = await store_credential(
        db, owner_id=user.id, kind=KIND, label="CarPlay",
        payload={"digest": hash_token(proof)},
        metadata={"loginId": str(login.id), "sessionId": str(session.id)},
    )
    await db.commit()
    return Access(token=f"{record.id}.{proof}", expiresAt=int(min(login.expires_at, now + LIFETIME).timestamp()))


@router.delete("/access", status_code=204)
async def revoke(grant: Annotated[Grant, Depends(require_grant)], db: DB) -> Response:
    await db.delete(grant.record)
    await db.commit()
    return Response(status_code=204)


class VoiceStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sdp_offer: str | None = Field(default=None, min_length=5, max_length=65_536, repr=False)


class VoiceAccess(BaseModel):
    sessionId: UUID
    connectionId: UUID
    transport: Literal['pcm', 'webrtc']
    sdpAnswer: str | None = Field(default=None, repr=False)


@router.post("/voice", response_model_exclude_none=True)
async def start_voice(grant: Annotated[Grant, Depends(require_personal)], db: DB, body: VoiceStart | None = None) -> VoiceAccess:
    # The server selects the default voice model and the personal starting chat.
    try:
        result = await voice_coordinator.start(db, grant.session_id, grant.user.id, body.sdp_offer if body else None,
                                               None, carplay_grant_id=grant.record.id)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code) from exc
    except ProviderError as exc:
        raise ApiError(502, exc.public_code) from exc
    except PseudonymizationError as exc:
        raise ApiError(502, str(exc)) from exc
    return VoiceAccess(sessionId=grant.session_id, connectionId=UUID(result['connectionId']),
                       transport=result.get('transport', 'webrtc'), sdpAnswer=result.get('sdpAnswer'))


@router.delete('/voice/{connection_id}', status_code=204)
async def cancel_start(connection_id: UUID, grant: Annotated[Grant, Depends(require_grant)]) -> Response:
    live = voice_coordinator.live.get(connection_id)
    if (not live or live.carplay_grant_id != grant.record.id or live.user_id != grant.user.id
            or grant.record.metadata_json.get('connectionId') != str(connection_id)):
        raise ApiError(404, 'voice.notActive')
    await voice_coordinator.stop(connection_id)
    return Response(status_code=204)

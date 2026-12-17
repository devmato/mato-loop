"""Locked-device access to a single personal chat, never a general login."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.assistant_errors import assistant_api_error
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.assistant import AssistantSettings, ensure_personal_chat
from mato_loop_backend.auth.sessions import require_login_session
from mato_loop_backend.automations import AutomationError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.message_content import canonical_assistant_content
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    Credential,
    LoginSession,
    Message,
    QuestionRequest,
    UserAccount,
)
from mato_loop_backend.security import hash_token, read_credential, store_credential
from mato_loop_backend.sessions import service as session_service
from mato_loop_backend.sessions.contracts import SendMessageRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session
from mato_loop_backend.settings import SettingsStore

DB = Annotated[AsyncSession, Depends(get_db_session)]
KIND = "ios.carplay.v1"
LIFETIME = timedelta(days=7)


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/carplay", dependencies=[Depends(_private)])


class OptIn(BaseModel):
    enabled: Literal[True]


class Access(BaseModel):
    token: str = Field(repr=False)
    expiresAt: int


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=2000)


class Result(BaseModel):
    status: Literal["pending", "approval", "input", "failed", "unspoken", "answer"]
    answer: str | None = None


@dataclass(frozen=True)
class Grant:
    record: Credential
    user: UserAccount
    session_id: UUID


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
        Credential.user_id == user.id, Credential.kind == KIND,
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


async def _grant(db: DB, authorization: Annotated[str | None, Header()] = None) -> Grant:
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


@router.delete("/access", status_code=204)
async def revoke(grant: Annotated[Grant, Depends(_grant)], db: DB) -> Response:
    await db.delete(grant.record)
    await db.commit()
    return Response(status_code=204)


async def _personal(grant: Annotated[Grant, Depends(_grant)], db: DB) -> Grant:
    settings = await SettingsStore.load(db, AssistantSettings, user_id=grant.user.id)
    if settings.session_id != grant.session_id:
        raise ApiError(401, "auth.sessionExpired")
    return grant


async def _reject_duplicate(db: AsyncSession, run_id: UUID, user_id: UUID, *, requested_session_id: UUID) -> None:
    # IDs are minted here, never supplied by a client. Never bind a grant to an existing run.
    if await session_service.find_message_submission(db, user_id, run_id):
        raise SessionServiceError(409, "http.conflict")


@router.post("/turns", status_code=202)
async def send(turn: Turn, grant: Annotated[Grant, Depends(_personal)], db: DB) -> dict[str, UUID]:
    if turn.content.startswith("/"):
        raise ApiError(422, "validation.invalid", field="content")
    # The ordinary send commits this binding with run admission. No caller-supplied
    # session, command, profile, continuation, approval, or deduplication key.
    run_id = uuid4()
    grant.record.metadata_json = {**grant.record.metadata_json, "runId": str(run_id)}
    try:
        await session_service.send_message(
            grant.session_id, SendMessageRequest(content=turn.content, run_id=run_id), grant.user, db,
            attachments=None, owned_session_query=get_owned_session,
            duplicate_submission=_reject_duplicate, message_serializer=message_payload,
        )
    except SessionServiceError as exc:
        raise assistant_api_error(exc) from exc
    return {"runId": run_id}


@router.get("/turns/{run_id}", response_model_exclude_none=True)
async def result(run_id: UUID, grant: Annotated[Grant, Depends(_personal)], db: DB) -> Result:
    if grant.record.metadata_json.get("runId") != str(run_id):
        raise ApiError(404, "session.notFound")
    try:
        session = await get_owned_session(db, grant.session_id, grant.user.id)
    except SessionServiceError as exc:
        raise assistant_api_error(exc) from exc
    run = await db.get(AgentRun, run_id)
    if (not session or not run or run.session_id != grant.session_id or run.parent_run_id
            or run.created_at + timedelta(minutes=2) <= datetime.now(UTC)):
        raise ApiError(404, "session.notFound")
    if run.status == "waiting_approval":
        return Result(status="approval")
    if run.status == "waiting_input":
        return Result(status="input")
    if run.status in {"queued", "running"}:
        return Result(status="pending")
    if run.status != "completed" or not run.result_message_id:
        return Result(status="failed")

    # A fast external decision must not turn a sensitive interaction into speech.
    if await db.scalar(select(or_(
        exists().where(ApprovalRequest.run_id == run_id),
        exists().where(QuestionRequest.run_id == run_id),
        exists().where(Message.session_id == run.session_id, Message.role == "user",
                       Message.provider_data["_matoloop"]["continuationRunId"].astext == str(run_id)),
    ))):
        return Result(status="unspoken")
    message = await db.get(Message, run.result_message_id)
    if (not message or message.session_id != run.session_id or message.role != "assistant"
            or message.generation_status != "completed" or message.error_code or message.tool_calls
            or message.provider_data.get("_matoloop", {}).get("origin") == "host"):
        return Result(status="unspoken")
    text = canonical_assistant_content(message.content).strip()
    if not text or len(text) > 800 or "```" in text:
        return Result(status="unspoken")
    return Result(status="answer", answer=text)

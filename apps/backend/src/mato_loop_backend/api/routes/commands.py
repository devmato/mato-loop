from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import ChatSession, UserAccount
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.commands import command_catalog
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session

router = APIRouter(prefix="/commands", dependencies=[Depends(require_user)])


class CommandCatalogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: UUID | None = None


class CommandItem(BaseModel):
    name: str
    label: str
    description: str
    source: str
    icon: str
    disabled_reason: str | None = Field(alias="disabledReason")
    group: str
    group_label: str = Field(alias="groupLabel")
    argument: str
    aliases: list[str]


class CommandCatalogResponse(BaseModel):
    items: list[CommandItem]


@router.post("/catalog", response_model=CommandCatalogResponse)
async def catalog(payload: CommandCatalogRequest, user: Annotated[UserAccount, Depends(require_user)],
                  db: Annotated[AsyncSession, Depends(get_db_session)]) -> dict:
    try:
        if payload.session_id:
            session = await get_owned_session(db, payload.session_id, user.id)
            if session is None:
                raise SessionServiceError(404, "session.notFound")
        else:
            session = ChatSession(user_id=user.id)
        return {"items": await command_catalog(db, session)}
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code, field=exc.field, params=exc.params) from exc

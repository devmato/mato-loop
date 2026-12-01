from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import TokenUsage, UserAccount
from mato_loop_backend.security import require_admin, require_user

router = APIRouter(prefix="/token-usage")


class UsageRow(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    user_id: UUID
    username: str
    provider_id: UUID
    provider_name: str
    model_id: str
    purpose: str
    attempts: int
    incomplete: int
    missing: int
    missing_input: int
    missing_output: int
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cached_input_tokens: int | None
    cache_write_input_tokens: int | None
    reasoning_tokens: int | None


async def _usage(
    db: AsyncSession, user_id: UUID | None, days: int | None,
) -> list[UsageRow]:
    statement = (
        select(
            TokenUsage.user_id, UserAccount.username, TokenUsage.provider_id, TokenUsage.provider_name,
            TokenUsage.model_id, TokenUsage.purpose,
            func.count().label("attempts"),
            func.count().filter(TokenUsage.status != "completed").label("incomplete"),
            func.count().filter(or_(
                TokenUsage.status != "completed",
                TokenUsage.input_tokens.is_(None),
                TokenUsage.output_tokens.is_(None),
            )).label("missing"),
            func.count().filter(TokenUsage.input_tokens.is_(None)).label("missing_input"),
            func.count().filter(TokenUsage.output_tokens.is_(None)).label("missing_output"),
            func.sum(TokenUsage.input_tokens).label("input_tokens"),
            func.sum(TokenUsage.output_tokens).label("output_tokens"),
            func.sum(TokenUsage.total_tokens).label("total_tokens"),
            func.sum(TokenUsage.cached_input_tokens).label("cached_input_tokens"),
            func.sum(TokenUsage.cache_write_input_tokens).label("cache_write_input_tokens"),
            func.sum(TokenUsage.reasoning_tokens).label("reasoning_tokens"),
        )
        .join(UserAccount, UserAccount.id == TokenUsage.user_id)
        .group_by(
            TokenUsage.user_id, UserAccount.username, TokenUsage.provider_id, TokenUsage.provider_name,
            TokenUsage.model_id, TokenUsage.purpose,
        )
        .order_by(UserAccount.username, TokenUsage.provider_name, TokenUsage.model_id, TokenUsage.purpose)
    )
    if user_id is not None:
        statement = statement.where(TokenUsage.user_id == user_id)
    if days is not None:
        statement = statement.where(TokenUsage.created_at >= datetime.now(UTC) - timedelta(days=days))
    return [UsageRow.model_validate(row._mapping) for row in (await db.execute(statement)).all()]


@router.get("/me", response_model=list[UsageRow])
async def my_usage(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    period: Literal["7", "30", "365", "all"] = "30",
) -> list[UsageRow]:
    return await _usage(db, user.id, None if period == "all" else int(period))


@router.get("/users", response_model=list[UsageRow])
async def users_usage(
    _admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    period: Literal["7", "30", "365", "all"] = "30",
) -> list[UsageRow]:
    return await _usage(db, None, None if period == "all" else int(period))

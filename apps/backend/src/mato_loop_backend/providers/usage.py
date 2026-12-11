from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models.token_usage import TokenUsage
from mato_loop_backend.providers.anthropic_pricing import anthropic_cost_columns
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


@dataclass(frozen=True, slots=True)
class UsageContext:
    user_id: UUID
    purpose: str
    session_id: UUID | None = None
    run_id: UUID | None = None
    parent_session_id: UUID | None = None


class EstimatedUsageCost(BaseModel):
    usd: Decimal | None
    unpricedAttempts: int


class SessionChatUsage(BaseModel):
    inputTokens: int | None = None
    outputTokens: int | None = None
    cachedInputTokens: int | None = None
    uncachedInputTokens: int | None = None
    cacheWriteInputTokens: int | None = None
    cacheHitPercentage: int | None = None
    modelCalls: int = 0
    callsWithUsage: int = 0
    callsWithCache: int = 0
    providerCost: EstimatedUsageCost | None = None


async def session_chat_usage(
    db: AsyncSession, session_id: UUID, user_id: UUID, *, model: ModelConfig | None = None,
    anthropic_provider_id: UUID | None = None,
) -> SessionChatUsage:
    # Compute both sides of the rate from the same calls, including explicit misses.
    cache_reported = (
        (TokenUsage.input_tokens >= 0) & (TokenUsage.cached_input_tokens >= 0)
        & (TokenUsage.cached_input_tokens <= TokenUsage.input_tokens)
    )
    statement = select(
        func.sum(TokenUsage.input_tokens),
        func.sum(TokenUsage.output_tokens),
        func.sum(TokenUsage.cached_input_tokens),
        func.sum(TokenUsage.cache_write_input_tokens),
        func.sum(TokenUsage.cached_input_tokens).filter(cache_reported),
        func.sum(TokenUsage.input_tokens).filter(cache_reported),
        func.count(),
        func.count().filter(TokenUsage.input_tokens.is_not(None), TokenUsage.output_tokens.is_not(None)),
        func.count().filter(cache_reported),
    ).where(
        TokenUsage.session_id == session_id,
        TokenUsage.user_id == user_id,
        TokenUsage.purpose == "chat",
        TokenUsage.status == "completed",
    )
    if model is not None:
        statement = statement.where(TokenUsage.provider_id == model.provider_id, TokenUsage.model_id == model.model_id)
    (input_tokens, output_tokens, cached_tokens, written_tokens, hit_tokens, measured_input,
     calls, calls_with_usage, calls_with_cache) = (await db.execute(statement)).one()
    provider_cost = None
    if anthropic_provider_id is not None:
        usd, unpriced = (await db.execute(select(*anthropic_cost_columns()).where(
            TokenUsage.session_id == session_id,
            TokenUsage.user_id == user_id,
            TokenUsage.provider_id == anthropic_provider_id,
        ))).one()
        provider_cost = EstimatedUsageCost(usd=usd, unpricedAttempts=unpriced)
    return SessionChatUsage(
        inputTokens=input_tokens, outputTokens=output_tokens,
        cachedInputTokens=cached_tokens, cacheWriteInputTokens=written_tokens,
        uncachedInputTokens=measured_input - hit_tokens if calls and calls == calls_with_cache else None,
        cacheHitPercentage=100 * hit_tokens // measured_input if measured_input else None,
        modelCalls=calls, callsWithUsage=calls_with_usage, callsWithCache=calls_with_cache,
        providerCost=provider_cost,
    )


async def start_attempt(
    context: UsageContext, provider: LlmProviderConfig, model: ModelConfig,
) -> UUID:
    attempt_id = uuid4()
    async with AsyncSessionFactory() as db:
        db.add(TokenUsage(
            id=attempt_id, user_id=context.user_id, session_id=context.session_id,
            run_id=context.run_id, provider_id=provider.id, provider_name=provider.name,
            model_id=model.model_id, purpose=context.purpose, status="pending",
        ))
        await db.commit()
    return attempt_id


async def finish_attempt(
    attempt_id: UUID, usage: dict[str, int], *, status: str = "completed",
) -> None:
    async with AsyncSessionFactory() as db:
        item = await db.get(TokenUsage, attempt_id)
        if item is None:
            raise RuntimeError("Token usage attempt no longer exists")
        for key in (
            "input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
            "cache_write_input_tokens", "reasoning_tokens",
        ):
            value = usage.get(key)
            if type(value) is int and 0 <= value <= 2**63 - 1:
                setattr(item, key, value)
        item.status = status
        await db.commit()

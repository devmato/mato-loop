from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from pydantic.alias_generators import to_camel
from sqlalchemy import case, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models.session import ChatSession
from mato_loop_backend.models.token_usage import TokenUsage
from mato_loop_backend.providers.anthropic_pricing import anthropic_cost_nanos
from mato_loop_backend.providers.base import ReportedUsage
from mato_loop_backend.providers.deepseek_pricing import deepseek_cost_nanos
from mato_loop_backend.providers.openai_pricing import openai_cost_nanos
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


@dataclass(frozen=True, slots=True)
class UsageContext:
    user_id: UUID
    purpose: str
    session_id: UUID | None = None
    run_id: UUID | None = None
    parent_session_id: UUID | None = None


UsageSource = Literal["reported", "estimated"]


@dataclass(frozen=True, slots=True)
class UsageMetric:
    unit: str
    estimate: Callable[[], ColumnElement] | None = None

    def columns(self):
        nanos = self.estimate() if self.estimate else case(
            (TokenUsage.reported_usage_unit == self.unit, TokenUsage.reported_usage_nanos),
        )
        return func.sum(nanos).label("usage_nanos"), (func.count() - func.count(nanos)).label("missing_attempts")

    def summarize(self, nanos: Decimal | int | None, missing: int) -> UsageTotal:
        return UsageTotal(unit=self.unit, source="estimated" if self.estimate else "reported",
                          amount=Decimal(nanos).scaleb(-9) if nanos is not None else None,
                          missingAttempts=missing)


def provider_usage_metric(provider: LlmProviderConfig) -> UsageMetric | None:
    if provider.adapter_type == "anthropic":
        return UsageMetric("USD", anthropic_cost_nanos)
    if provider.adapter_type == "github-copilot":
        return UsageMetric("github_ai_credit")
    if provider.adapter_type == "openai-compatible":
        base_url = str(provider.config.get("base_url", "")).rstrip("/")
        api_type = provider.config.get("api_type", "chat_completions")
        if api_type in ("responses", "chat_completions"):
            if base_url == "https://api.openai.com/v1":
                return UsageMetric("USD", openai_cost_nanos)
            if base_url in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
                return UsageMetric("USD", deepseek_cost_nanos)
        if api_type == "messages" and base_url == "https://api.deepseek.com/anthropic/v1":
            return UsageMetric("USD", deepseek_cost_nanos)
    return None


class UsageTotal(BaseModel):
    amount: Decimal | None
    unit: str
    source: UsageSource
    missingAttempts: int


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
    providerUsage: UsageTotal | None = None


def _cache_reported():
    # Compute both sides of the rate from the same calls, including explicit misses.
    return (
        (TokenUsage.input_tokens >= 0) & (TokenUsage.cached_input_tokens >= 0)
        & (TokenUsage.cached_input_tokens <= TokenUsage.input_tokens)
    )


def usage_count_columns():
    """Use the same attempt and missing-data semantics in settings and account reports."""
    return (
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


async def account_token_usage(db: AsyncSession, user_id: UUID, days: int | None) -> dict:
    """Return the owner's full total and bounded detail from the same snapshot."""
    limit = 50
    dimensions = (TokenUsage.provider_name, TokenUsage.provider_id, TokenUsage.model_id, TokenUsage.purpose)
    cache = _cache_reported()
    statement = select(
        *dimensions, *usage_count_columns(), func.count(TokenUsage.total_tokens).label("reported_totals"),
        func.count().filter(cache).label("calls_with_cache"),
        func.sum(TokenUsage.cached_input_tokens).filter(cache).label("hits"),
        func.sum(TokenUsage.input_tokens).filter(cache).label("measured"),
    ).where(TokenUsage.user_id == user_id)
    if days is not None:
        statement = statement.where(TokenUsage.created_at >= datetime.now(UTC) - timedelta(days=days))
    # First row is the total, last extra row only detects truncation.
    statement = statement.group_by(func.grouping_sets(tuple_(), tuple_(*dimensions))).order_by(
        TokenUsage.provider_id.is_(None).desc(), func.count().desc(), *dimensions,
    ).limit(limit + 2)
    rows = (await db.execute(statement)).mappings().all()

    def summary(row):
        values = {
            to_camel(key): str(value) if isinstance(value, (str, UUID)) else int(value)
            for key, value in row.items() if value is not None and key not in {"hits", "measured", "reported_totals"}
        }
        if row.reported_totals != row.attempts:
            values.pop("totalTokens", None)
        if row.measured:
            values["cacheHitPercentage"] = int(100 * row.hits // row.measured)
        return values

    return {
        "account": summary(rows[0]),
        "breakdown": [summary(row) for row in rows[1:limit + 1]],
        "breakdownTruncated": len(rows) > limit + 1,
    }


async def session_chat_usage(
    db: AsyncSession, session_id: UUID, user_id: UUID, *, model: ModelConfig | None = None,
    metric: UsageMetric | None = None,
) -> SessionChatUsage:
    cache_reported = _cache_reported()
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
    provider_usage = None
    if model is not None and metric is not None:
        nanos, missing = (await db.execute(select(*metric.columns()).where(
            TokenUsage.session_id == session_id,
            TokenUsage.user_id == user_id,
            TokenUsage.provider_id == model.provider_id,
        ))).one()
        provider_usage = metric.summarize(nanos, missing)
    return SessionChatUsage(
        inputTokens=input_tokens, outputTokens=output_tokens,
        cachedInputTokens=cached_tokens, cacheWriteInputTokens=written_tokens,
        uncachedInputTokens=measured_input - hit_tokens if calls and calls == calls_with_cache else None,
        cacheHitPercentage=100 * hit_tokens // measured_input if measured_input else None,
        modelCalls=calls, callsWithUsage=calls_with_usage, callsWithCache=calls_with_cache,
        providerUsage=provider_usage,
    )


async def session_token_usage(db: AsyncSession, session_id: UUID, user_id: UUID) -> dict:
    """Sum completed calls across all purposes, including direct subagents, in one snapshot."""
    max_subagents = 10
    children = select(ChatSession.id).where(ChatSession.user_id == user_id, ChatSession.parent_session_id == session_id)
    # ROLLUP returns the total even when the per-agent breakdown is capped.
    rows = await db.execute(select(
        TokenUsage.session_id,
        func.sum(TokenUsage.input_tokens).label("inputTokens"),
        func.sum(TokenUsage.cached_input_tokens).label("cachedInputTokens"),
        func.sum(TokenUsage.output_tokens).label("outputTokens"),
        func.count().label("modelCalls"),
        func.count().filter(TokenUsage.input_tokens.is_(None) | TokenUsage.output_tokens.is_(None)).label("missingUsage"),
    ).where(
        TokenUsage.user_id == user_id, TokenUsage.status == "completed",
        (TokenUsage.session_id == session_id) | TokenUsage.session_id.in_(children),
    ).group_by(func.rollup(TokenUsage.session_id)).having(TokenUsage.session_id.is_distinct_from(session_id)).order_by(
        TokenUsage.session_id.is_(None).desc(), func.max(TokenUsage.created_at).desc(), TokenUsage.session_id,
    ).limit(max_subagents + 2))  # Total and one extra row to detect truncation.
    result = {}
    subagents = []
    for row in rows.mappings():
        if not row.modelCalls:
            continue
        counts = {key: int(value) for key, value in row.items() if key != "session_id" and value is not None}
        if row.session_id is None:
            result["session"] = counts
        elif len(subagents) < max_subagents:
            subagents.append({"sessionId": str(row.session_id), **counts})
        else:
            result["subagentsTruncated"] = True
    if subagents:
        result["subagents"] = subagents
    return result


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
    attempt_id: UUID, usage: dict[str, int], *, status: str = "completed", reported_usage: ReportedUsage | None = None,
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
        if reported_usage is not None:
            item.reported_usage_nanos = reported_usage.nano_units
            item.reported_usage_unit = reported_usage.unit
        item.status = status
        await db.commit()

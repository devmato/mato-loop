from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models.token_usage import TokenUsage
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


@dataclass(frozen=True, slots=True)
class UsageContext:
    user_id: UUID
    purpose: str
    session_id: UUID | None = None
    run_id: UUID | None = None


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

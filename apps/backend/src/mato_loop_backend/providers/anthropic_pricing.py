from __future__ import annotations

from decimal import Decimal

from sqlalchemy import Numeric, case, cast, func
from sqlalchemy.sql import ColumnElement

from mato_loop_backend.models.token_usage import TokenUsage

# Standard Messages API list prices in nano-USD per token, as of 2026-12-11.
# https://platform.claude.com/docs/en/about-claude/pricing
# The adapter uses the default five-minute prompt cache and standard inference.
_RATES = (
    (("claude-fable-5-2", "claude-mythos-5-2"), (8000, 40000, 10000, 200)),
    (("claude-fable-5-1", "claude-mythos-5-1"), (10000, 50000, 12500, 250)),
    (("claude-fable-5", "claude-mythos-5"), (10000, 50000, 12500, 1000)),
    (("claude-opus-5-5",), (4000, 20000, 5000, 200)),
    (("claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
      "claude-opus-4-5", "claude-opus-4-5-20251101"), (5000, 25000, 6250, 500)),
    (("claude-opus-4-1", "claude-opus-4-1-20250805", "claude-opus-4-0",
      "claude-opus-4-20250514"), (15000, 75000, 18750, 1500)),
    (("claude-sonnet-5-5",), (2000, 10000, 2500, 100)),
    (("claude-sonnet-5",), (2000, 10000, 2500, 200)),
    (("claude-sonnet-4-6", "claude-sonnet-4-5", "claude-sonnet-4-5-20250929",
      "claude-sonnet-4-0", "claude-sonnet-4-20250514"), (3000, 15000, 3750, 300)),
    (("claude-haiku-4-5", "claude-haiku-4-5-20251001"), (1000, 5000, 1250, 100)),
)


def anthropic_cost_columns() -> tuple[ColumnElement[Decimal], ColumnElement[int]]:
    usage = TokenUsage
    reads = func.coalesce(usage.cached_input_tokens, 0)
    writes = func.coalesce(usage.cache_write_input_tokens, 0)
    uncached = cast(usage.input_tokens, Numeric) - reads - writes

    def price(rates: tuple[int, int, int, int]) -> ColumnElement[Decimal]:
        input_rate, output_rate, write_rate, read_rate = rates
        return (uncached * input_rate + cast(usage.output_tokens, Numeric) * output_rate
                + cast(writes, Numeric) * write_rate + cast(reads, Numeric) * read_rate)

    nano_usd = case(
        (usage.status != "completed", None),
        (uncached < 0, None),
        (usage.model_id == "claude-haiku-5-5", case(
            (usage.input_tokens > 100_000, price((500, 2500, 625, 50))),
            else_=price((100, 500, 125, 10)),
        )),
        *((usage.model_id.in_(models), price(rates)) for models, rates in _RATES),
    )
    return (
        (func.sum(nano_usd) / Decimal(1_000_000_000)).label("estimated_usd"),
        (func.count() - func.count(nano_usd)).label("unpriced_attempts"),
    )

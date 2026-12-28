from __future__ import annotations

from sqlalchemy import Numeric, case, cast, func
from sqlalchemy.sql import ColumnElement

from mato_loop_backend.models.token_usage import TokenUsage

# Standard API prices in nano-USD per token: input, output, cached input, 30-minute write.
# https://developers.openai.com/api/docs/pricing.md (2026-12-28)
# Without a separate cache rate, use ordinary input pricing.
_CONTEXT_RATES = (
    (("gpt-6.3-astra", "gpt-6.2-astra"), (8000, 40000, 400, 10000)),
    (("gpt-6.2-sol", "gpt-6.1-sol"), (2000, 10000, 100, 2500)),
    (("gpt-6.1-terra",), (1000, 5000, 50, 1250)),
    (("gpt-6-luna",), (100, 500, 10, 125)),
    (("gpt-6-astra",), (10000, 50000, 1000, 12500)),
    (("gpt-6-sol",), (2000, 10000, 200, 2500)),
    (("gpt-5.6-sol",), (5000, 30000, 500, 6250)),
    (("gpt-5.6-terra",), (2000, 12000, 200, 2500)),
    (("gpt-5.6-luna",), (200, 1200, 20, 250)),
    (("gpt-5.5",), (5000, 30000, 500, 5000)),
    (("gpt-5.5-pro", "gpt-5.4-pro"), (30000, 180000, 30000, 30000)),
    (("gpt-5.4",), (2500, 15000, 250, 2500)),
)
_FLAT_RATES = (
    (("chat-latest",), (5000, 30000, 500, 5000)),
    (("gpt-5.4-mini",), (750, 4500, 75, 750)),
    (("gpt-5.4-nano",), (200, 1250, 20, 200)),
    (("gpt-5.2",), (1750, 14000, 175, 1750)),
    (("gpt-5.2-pro",), (21000, 168000, 21000, 21000)),
    (("gpt-5.1",), (1250, 10000, 125, 1250)),
    (("gpt-4.1", "gpt-4.1-2025-04-14"), (2000, 8000, 500, 2000)),
    (("gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"), (400, 1600, 100, 400)),
    (("gpt-4o", "gpt-4o-2024-08-06", "gpt-4o-2024-11-20"), (2500, 10000, 1250, 2500)),
    (("gpt-4o-mini", "gpt-4o-mini-2024-07-18"), (150, 600, 75, 150)),
)


def openai_cost_nanos() -> ColumnElement:
    usage = TokenUsage
    reads = cast(func.coalesce(usage.cached_input_tokens, 0), Numeric)
    writes = cast(func.coalesce(usage.cache_write_input_tokens, 0), Numeric)
    uncached = cast(usage.input_tokens, Numeric) - reads - writes
    output = cast(usage.output_tokens, Numeric)

    def price(rates: tuple[int, int, int, int], *, long_context: bool = False) -> ColumnElement:
        input_rate, output_rate, read_rate, write_rate = rates
        inputs = uncached * input_rate + reads * read_rate + writes * write_rate
        # The threshold includes cached tokens and applies to the entire request.
        if long_context:
            return inputs * 2 + output * (output_rate * 3 // 2)
        return inputs + output * output_rate

    return case(
        (usage.status != "completed", None),
        (uncached < 0, None),
        *((usage.model_id.in_(models), case(
            (usage.input_tokens > 272_000, price(rates, long_context=True)), else_=price(rates),
        )) for models, rates in _CONTEXT_RATES),
        *((usage.model_id.in_(models), price(rates)) for models, rates in _FLAT_RATES),
    )

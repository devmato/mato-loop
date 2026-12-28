from __future__ import annotations

from datetime import date

from sqlalchemy import Date, Numeric, case, cast, extract, func
from sqlalchemy.sql import ColumnElement

from mato_loop_backend.models.token_usage import TokenUsage

# Off-peak nano-USD per token: uncached input, output, cached input.
# https://api-docs.deepseek.com/quick_start/pricing/ (2026-12-28)
_RATES = (
    (("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"), (150, 600, 3)),
    (("deepseek-v4-pro",), (660, 1980, 22)),
)

# State Council holiday periods, including adjusted days off. Weekends are always off-peak.
# http://www.ahjgbzw.gov.cn/content/detail/690a92167f8b9a23198b456c.html
# https://www.gov.cn/zhengce/zhengceku/202611/content_7085102.htm
_HOLIDAYS = tuple(
    date(year, month, day)
    for year, periods in (
        (2026, ((1, 1, 3), (2, 15, 23), (4, 4, 6), (5, 1, 5), (6, 19, 21), (9, 25, 27), (10, 1, 7))),
        (2027, ((1, 1, 3), (2, 5, 13), (4, 3, 5), (5, 1, 5), (6, 9, 9), (9, 15, 15), (10, 1, 7))),
    )
    for month, first, last in periods
    for day in range(first, last + 1)
)


def deepseek_cost_nanos() -> ColumnElement:
    usage = TokenUsage
    utc = func.timezone("UTC", usage.created_at)
    hour = extract("hour", utc)
    peak = (
        (hour.between(1, 3) | hour.between(6, 9))
        & (extract("isodow", utc) <= 5)
        & cast(utc, Date).not_in(_HOLIDAYS)
    )
    reads = cast(usage.cached_input_tokens, Numeric)
    uncached = cast(usage.input_tokens, Numeric) - reads
    output = cast(usage.output_tokens, Numeric)
    cost = case(
        (usage.status != "completed", None),
        ((uncached < 0) | (reads < 0) | (output < 0), None),
        *((usage.model_id.in_(models), uncached * miss + output * generated + reads * hit)
          for models, (miss, generated, hit) in _RATES),
    )
    return cost * case((peak, 2), else_=1)

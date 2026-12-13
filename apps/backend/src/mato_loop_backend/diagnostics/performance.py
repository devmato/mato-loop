from __future__ import annotations

from collections import defaultdict
from math import ceil, isfinite
from typing import Any, Literal, get_args

FrontendKind = Literal["sessionOpen", "homeOpen", "interaction", "longTask", "transcript", "markdown", "request"]
PerformanceVariant = Literal[
    "home", "mountCold", "mountWarm",
    "cold", "warm", "deepLink", "older", "newer", "window", "composer", "controlCenter", "firstView", "metadata", "detail", "other",
]
PerformanceMetric = Literal[
    "durationMs", "dbSqlMs", "dbCheckoutMs", "dbStatementCount", "historyPageMs", "serializationMs",
    "responseBytes", "requestCount",
]
PERFORMANCE_EVENTS = ("http.request", *(f"frontend.{kind}" for kind in get_args(FrontendKind)))
MAX_SUMMARY_ROWS = 4_000
MAX_SUMMARY_GROUPS = 60


def summarize_performance(rows: list[Any], metric: PerformanceMetric) -> dict[str, Any]:
    groups = defaultdict(list)
    for row in rows[:MAX_SUMMARY_ROWS]:
        version, front_version, variant, comparison, duration, route = row[1:]
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not isfinite(duration):
            continue
        event_type = row[0]
        if event_type == "http.request":
            cohort = "comparison" if comparison is True else "operational"
        else:
            cohort = "clientSlow" if event_type in ("frontend.interaction", "frontend.longTask") else "client"
        groups[(event_type, version, front_version, variant, route, cohort)].append(duration)

    items = []
    for (event_type, version, front_version, variant, route, cohort), durations in sorted(
        groups.items(), key=lambda item: (-len(item[1]), str(item[0])),
    )[:MAX_SUMMARY_GROUPS]:
        count = len(durations)
        comparable = cohort in ("comparison", "client")
        if comparable:
            durations.sort()
        if metric != "durationMs":
            threshold = None
        elif event_type in ("http.request", "frontend.request"):
            threshold = 250
        elif event_type in ("frontend.sessionOpen", "frontend.homeOpen"):
            threshold = 100 if variant in ("warm", "mountWarm") else 200
        elif event_type == "frontend.interaction" and variant != "composer":
            threshold = 100
        else:
            threshold = 50
        items.append({
            "eventType": event_type, "version": version, "frontVersion": front_version,
            "variant": variant, "route": route, "cohort": cohort, "count": count,
            "max": round(durations[-1] if comparable else max(durations), 3), "slowThresholdMs": threshold,
            "slowCount": sum(value >= threshold for value in durations) if threshold is not None else None,
            "mean": round(sum(durations) / count, 3) if comparable else None,
            "median": round((durations[(count - 1) // 2] + durations[count // 2]) / 2, 3) if comparable else None,
            "p95": round(durations[ceil(count * 0.95) - 1], 3) if comparable and count >= 20 else None,
        })
    return {
        "items": items,
        "metric": metric,
        "truncated": len(rows) > MAX_SUMMARY_ROWS or len(groups) > MAX_SUMMARY_GROUPS,
        "sampling": {
            "comparison": "HTTP samples selected independently of duration, with a per-process cap.",
            "operational": "Legacy or duration-dependent HTTP samples; not suitable for percentiles.",
            "client": "Observed browser samples; coverage depends on the browser and collector limits.",
            "clientSlow": "Thresholded browser events (clicks from 40 ms, long tasks from 50 ms). Counts and maxima describe observed events, not all interactions.",
        },
    }

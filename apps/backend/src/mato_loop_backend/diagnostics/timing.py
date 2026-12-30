"""Measure application latency without logging queries, data, or request URLs."""

from __future__ import annotations

import asyncio
import gc
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from random import random
from time import perf_counter, thread_time
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.routing import APIRoute
from sqlalchemy import event
from sqlalchemy.pool import AsyncAdaptedQueuePool
from starlette.responses import JSONResponse, Response

from mato_loop_backend import __version__

logger = logging.getLogger(__name__)
SLOW_REQUEST_MS = 250
# Give slow requests their own budget so fast comparisons cannot crowd them out.
REQUEST_SAMPLES_PER_MINUTE = {"slow": 30, "fast": 6, "comparison": 12}
_request_sample_minute = -1
_request_sample_counts: dict[str, int] = {}


@dataclass(frozen=True)
class RequestDiagnostic:
    user_id: UUID
    session_id: UUID | None
    variant: str


@dataclass
class Timing:
    task: asyncio.Task | None
    started: float
    checkout_s: float = 0
    sql_s: float = 0
    sql_count: int = 0
    serialization_s: float = 0
    diagnostic: RequestDiagnostic | None = None
    phases_s: dict[str, float] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def server_timing(self, elapsed_s: float) -> str:
        return (
            f"app;dur={elapsed_s * 1000:.2f}, "
            f"db_checkout;dur={self.checkout_s * 1000:.2f}, "
            f'db_sql;dur={self.sql_s * 1000:.2f};desc="{self.sql_count} statements", '
            f"serialize;dur={self.serialization_s * 1000:.2f}"
        )


_active: ContextVar[Timing | None] = ContextVar("active_timing", default=None)


def _current_task() -> asyncio.Task | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _current() -> Timing | None:
    timing = _active.get()
    # Detached tasks inherit ContextVars but do not belong to the triggering operation.
    return timing if timing is not None and timing.task is _current_task() else None


@contextmanager
def _operation() -> Iterator[Timing]:
    timing = Timing(task=_current_task(), started=perf_counter())
    token = _active.set(timing)
    try:
        yield timing
    finally:
        _active.reset(token)


def capture_request_diagnostic(user_id: UUID, *, variant: str, session_id: UUID | None = None) -> None:
    """Opt an authorized route into request diagnostics using server-defined labels."""
    if (timing := _current()) is not None:
        timing.diagnostic = RequestDiagnostic(user_id, session_id, variant)


@contextmanager
def request_phase(name: str) -> Iterator[None]:
    """Measure a named route phase; it can include SQL and serialization time."""
    timing = _current()
    if timing is None or timing.diagnostic is None:
        yield
        return
    started = perf_counter()
    try:
        yield
    finally:
        elapsed_s = perf_counter() - started
        timing.phases_s[name] = timing.phases_s.get(name, 0) + elapsed_s


def request_counter(name: str, count: int) -> None:
    """Record an existing size or count using a server-defined metric name."""
    timing = _current()
    if timing is not None and timing.diagnostic is not None:
        timing.counters[name] = timing.counters.get(name, 0) + count


def _sample_request(ended: float, bucket: str) -> bool:
    global _request_sample_minute
    minute = int(ended // 60)
    if minute != _request_sample_minute:
        _request_sample_minute = minute
        _request_sample_counts.clear()
    count = _request_sample_counts.get(bucket, 0)
    if count >= REQUEST_SAMPLES_PER_MINUTE[bucket]:
        return False
    _request_sample_counts[bucket] = count + 1
    return True


@contextmanager
def background_timing(name: str) -> Iterator[None]:
    """Record one iteration of a named, host-controlled background processor."""
    with _operation() as timing:
        try:
            yield
        finally:
            elapsed_s = perf_counter() - timing.started
            level = logging.INFO if elapsed_s * 1000 >= SLOW_REQUEST_MS else logging.DEBUG
            if logger.isEnabledFor(level):
                logger.log(level, "Background timing %s: %s", name, timing.server_timing(elapsed_s))


@contextmanager
def serialization_timing() -> Iterator[None]:
    timing = _current()
    started = perf_counter() if timing is not None else 0
    try:
        yield
    finally:
        if timing is not None:
            timing.serialization_s += perf_counter() - started


@contextmanager
def full_collection_times() -> Iterator[list[float]]:
    """Record full cyclic GC pauses, including those triggered on worker threads."""
    pauses = []
    started = None

    def observe(phase, info):
        nonlocal started
        if info['generation'] != 2:
            return
        if phase == 'start':
            started = perf_counter()
        elif started is not None:
            pauses.append(perf_counter() - started)
            started = None

    gc.callbacks.append(observe)
    try:
        yield pauses
    finally:
        gc.callbacks.remove(observe)


async def monitor_event_loop_lag() -> None:
    """Log one aggregate per minute when the process misses its wakeups."""
    with full_collection_times() as pauses:
        await _monitor_lag(pauses)


async def _monitor_lag(pauses: list[float]) -> None:
    loop = asyncio.get_running_loop()
    sample_interval = 0.1
    now = loop.time()
    while True:
        report_at = now + 60
        slow_samples = 0
        max_lag_s = 0.0
        while now < report_at:
            pauses.clear()
            expected = loop.time() + sample_interval
            cpu_start = thread_time()
            await asyncio.sleep(sample_interval)
            now = loop.time()
            lag_s = now - expected
            if lag_s > 0.1:
                slow_samples += 1
                if lag_s > max_lag_s:
                    max_lag_s, peak_end, peak_cpu_s = lag_s, now, thread_time() - cpu_start
                    peak_gc_s = sum(pauses)
        if slow_samples:
            logger.warning(
                "Event loop lag: max_ms=%.0f samples_over_100ms=%d peak_ended_ms_ago=%.0f "
                "peak_thread_cpu_ms=%.0f peak_elapsed_ms=%.0f peak_full_gc_ms=%.0f",
                max_lag_s * 1000, slow_samples, (now - peak_end) * 1000,
                peak_cpu_s * 1000, (max_lag_s + sample_interval) * 1000, peak_gc_s * 1000,
            )


class TimedQueuePool(AsyncAdaptedQueuePool):
    def connect(self):
        timing = _current()
        if timing is None:
            return super().connect()
        started = perf_counter()
        try:
            return super().connect()
        finally:
            timing.checkout_s += perf_counter() - started


def install_sql_timing(engine) -> None:
    @event.listens_for(engine, "before_cursor_execute")
    def before_cursor_execute(_conn, _cursor, _statement, _parameters, context, _executemany):
        if (timing := _current()) is not None:
            context._mato_sql_timing = (timing, perf_counter())

    def finish(context):
        if context is not None and (sample := getattr(context, "_mato_sql_timing", None)) is not None:
            timing, started = sample
            context._mato_sql_timing = None
            timing.sql_s += perf_counter() - started
            timing.sql_count += 1

    @event.listens_for(engine, "after_cursor_execute")
    def after_cursor_execute(_conn, _cursor, _statement, _parameters, context, _executemany):
        finish(context)

    @event.listens_for(engine, "handle_error")
    def handle_error(context):
        finish(context.execution_context)


class TimedJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        with serialization_timing():
            return super().render(content)


def _session_open_fields(request: Request, route: str, variant: str) -> dict[str, str]:
    if request.method != "GET" or route != "/sessions/{session_id}" or variant != "firstView":
        return {}
    values = request.headers.getlist("X-Session-Open-Id")
    if len(values) != 1:
        return {}
    try:
        return {"actionId": str(UUID(values[0]))}
    except ValueError:
        return {}


class TimedRoute(APIRoute):
    """Measure the API handler through response construction, not streaming."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def timed_handler(request: Request) -> Response:
            with _operation() as timing:
                response = await handler(request)
                ended = perf_counter()
            elapsed_s = ended - timing.started
            response.headers.append("Server-Timing", timing.server_timing(elapsed_s))
            diagnostic = timing.diagnostic
            comparison = diagnostic is not None and random() < 0.2 and _sample_request(ended, "comparison")
            bucket = "slow" if elapsed_s * 1000 >= SLOW_REQUEST_MS else "fast"
            if diagnostic is not None and (comparison or _sample_request(ended, bucket)):
                # The database session module imports the timing hooks above.
                from mato_loop_backend.diagnostics.service import schedule_diagnostic_event

                request_id = uuid4()
                response.headers["X-Request-ID"] = str(request_id)
                schedule_diagnostic_event(
                    diagnostic.user_id, "http.request", component="http", session_id=diagnostic.session_id,
                    correlation_id=request_id,
                    payload={
                        "method": request.method,
                        "route": self.path_format,
                        "variant": diagnostic.variant,
                        "version": __version__,
                        "comparisonSample": comparison,
                        "statusCode": response.status_code,
                        "responseBytes": len(response.body) if isinstance(response, JSONResponse) else None,
                        "durationMs": round(elapsed_s * 1000, 3),
                        "dbCheckoutMs": round(timing.checkout_s * 1000, 3),
                        "dbSqlMs": round(timing.sql_s * 1000, 3),
                        "dbStatementCount": timing.sql_count,
                        "serializationMs": round(timing.serialization_s * 1000, 3),
                        "phasesMs": {name: round(seconds * 1000, 3) for name, seconds in timing.phases_s.items()},
                        **_session_open_fields(request, self.path_format, diagnostic.variant),
                        **timing.counters,
                    },
                )
            return response

        return timed_handler

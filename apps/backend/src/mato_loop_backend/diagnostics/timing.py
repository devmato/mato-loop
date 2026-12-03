"""Measure application latency without logging queries, data, or request URLs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter

from fastapi.routing import APIRoute
from sqlalchemy import event
from sqlalchemy.pool import AsyncAdaptedQueuePool
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)


@dataclass
class Timing:
    task: asyncio.Task | None
    started: float
    checkout_s: float = 0
    sql_s: float = 0
    sql_count: int = 0
    serialization_s: float = 0

    def server_timing(self) -> str:
        return (
            f"app;dur={(perf_counter() - self.started) * 1000:.2f}, "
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


@contextmanager
def background_timing(name: str) -> Iterator[None]:
    """Record one iteration of a named, host-controlled background processor."""
    with _operation() as timing:
        try:
            yield
        finally:
            level = logging.INFO if perf_counter() - timing.started >= 0.250 else logging.DEBUG
            if logger.isEnabledFor(level):
                logger.log(level, "Background timing %s: %s", name, timing.server_timing())


@contextmanager
def serialization_timing() -> Iterator[None]:
    timing = _current()
    started = perf_counter() if timing is not None else 0
    try:
        yield
    finally:
        if timing is not None:
            timing.serialization_s += perf_counter() - started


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


class TimedRoute(APIRoute):
    """Report the session handler path through response construction, not streaming."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def timed_handler(request):
            with _operation() as timing:
                response = await handler(request)
                response.headers.append("Server-Timing", timing.server_timing())
                return response

        return timed_handler

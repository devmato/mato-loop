from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Text, bindparam, delete, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import AgentRun, ChatSession, DiagnosticEvent, UserAccount
from mato_loop_backend.settings import GeneralSettings, SettingsStore

logger = logging.getLogger("mato_loop_backend.diagnostics")
RETENTION_DAYS = 14
# ponytail: process-wide cap; add per-user queues only if diagnostics throughput needs it.
MAX_PENDING_EVENTS = 1_000
_pending_events: deque[tuple[Callable[..., Awaitable[None]], tuple[Any, ...], dict[str, Any]]] = deque()
_writer_task: asyncio.Task[None] | None = None
# Bind the measured JSON as text so the JSONB serializer does not encode it again.
_INSERT_EVENTS = DiagnosticEvent.__table__.insert().values(payload=bindparam("payload_json", type_=Text).cast(JSONB))


async def prune_diagnostic_events(
    db: AsyncSession, budget_bytes: int, *, excess_bytes: int | None = None,
) -> None:
    """Keep the newest payloads. The caller holds the global settings write lock."""
    size = DiagnosticEvent.payload_bytes
    if excess_bytes is None:
        stored = await db.scalar(select(func.coalesce(func.sum(size), 0)))
        excess_bytes = stored - budget_bytes
    if excess_bytes <= 0:
        return
    oldest = select(
        DiagnosticEvent.id,
        (func.sum(size).over(
            order_by=(DiagnosticEvent.created_at, DiagnosticEvent.id), rows=(None, 0),
        ) - size).label("bytes_before"),
    ).subquery()
    await db.execute(delete(DiagnosticEvent).where(
        DiagnosticEvent.id.in_(select(oldest.c.id).where(oldest.c.bytes_before < excess_bytes))
    ))


async def diagnostic_access_active(db: Any, user_id: UUID) -> bool:
    enabled = await db.scalar(
        select(UserAccount.id).where(
            UserAccount.id == user_id,
            UserAccount.is_active.is_(True),
            UserAccount.is_admin.is_(True),
            UserAccount.debug_token_hash.is_not(None),
        )
    )
    return isinstance(enabled, UUID)


def _encode_payload(payload: dict[str, Any]) -> tuple[str, int]:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return text, len(text.encode())


async def _store_diagnostics(db: AsyncSession, events: list[DiagnosticEvent]) -> None:
    if not events:
        return
    prepared = [(event, *_encode_payload(event.payload)) for event in events]
    # Share the lock with budget changes and writers in other processes.
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    budget = settings.debug_storage_budget_bytes
    stored = await db.scalar(select(func.coalesce(func.sum(DiagnosticEvent.payload_bytes), 0)))
    added = 0
    rows = []
    for row, encoded, size in prepared:
        if size > budget:
            encoded, size = _encode_payload({
                "truncated": True, "originalBytes": size, "availableKeys": sorted(row.payload),
            })
            if stored + added + size > budget:
                continue
        rows.append(dict(
            user_id=row.user_id, session_id=row.session_id, run_id=row.run_id, component=row.component,
            event_type=row.event_type, correlation_id=row.correlation_id, created_at=row.created_at,
            payload_json=encoded, payload_bytes=size,
        ))
        added += size
    if rows:
        await db.execute(_INSERT_EVENTS, rows)
        await prune_diagnostic_events(db, budget, excess_bytes=stored + added - budget)
    await db.commit()


async def record_diagnostic_event(
    user_id: UUID,
    event_type: str,
    *,
    component: str,
    session_id: UUID | None = None,
    run_id: UUID | None = None,
    correlation_id: str | UUID | None = None,
    payload: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> None:
    """Persist bounded diagnostics only while the owner's debug access is active."""
    try:
        async with AsyncSessionFactory() as db:
            if not await diagnostic_access_active(db, user_id):
                return
            if run_id is not None:
                run_session_id = await db.scalar(
                    select(AgentRun.session_id)
                    .join(ChatSession, ChatSession.id == AgentRun.session_id)
                    .where(AgentRun.id == run_id, ChatSession.user_id == user_id)
                )
                if run_session_id is None or (
                    session_id is not None and run_session_id != session_id
                ):
                    return
            elif session_id is not None and await db.scalar(
                select(ChatSession.id).where(
                    ChatSession.id == session_id, ChatSession.user_id == user_id
                )
            ) is None:
                return
            await _store_diagnostics(db, [DiagnosticEvent(
                user_id=user_id,
                session_id=session_id,
                run_id=run_id,
                component=component,
                event_type=event_type,
                correlation_id=str(correlation_id) if correlation_id is not None else None,
                payload=payload or {},
                created_at=occurred_at or datetime.now(UTC),
            )])
    except Exception as exc:
        logger.error(
            "Could not persist diagnostic event %s (%s)", event_type, type(exc).__name__
        )


async def _record_frontend_diagnostics(user_id: UUID, events: list[DiagnosticEvent]) -> None:
    try:
        async with AsyncSessionFactory() as db:
            if not await diagnostic_access_active(db, user_id):
                return
            session_ids = {row.session_id for row in events if row.session_id is not None}
            owned = set(await db.scalars(select(ChatSession.id).where(
                ChatSession.id.in_(session_ids), ChatSession.user_id == user_id,
            ))) if session_ids else set()
            await _store_diagnostics(db, [row for row in events if row.session_id is None or row.session_id in owned])
    except Exception as exc:
        logger.error("Could not persist frontend diagnostics (%s)", type(exc).__name__)


def _enqueue(writer: Callable[..., Awaitable[None]], args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
    global _writer_task
    if len(_pending_events) >= MAX_PENDING_EVENTS:
        logger.warning("Diagnostic event dropped because the pending limit was reached")
        return
    _pending_events.append((writer, args, kwargs))
    if _writer_task is None or _writer_task.done():
        _writer_task = asyncio.create_task(_write_pending_events())


def schedule_diagnostic_event(*args: Any, **kwargs: Any) -> None:
    """Record diagnostics outside the agent's critical path."""
    kwargs["occurred_at"] = datetime.now(UTC)
    _enqueue(record_diagnostic_event, args, kwargs)


def schedule_frontend_diagnostics(user_id: UUID, events: list[DiagnosticEvent]) -> None:
    _enqueue(_record_frontend_diagnostics, (user_id, events), {})


async def _write_pending_events() -> None:
    # Queue before checkout: the database already serializes diagnostic writes.
    while _pending_events:
        writer, args, kwargs = _pending_events.popleft()
        await writer(*args, **kwargs)


async def stop_diagnostic_writer() -> None:
    global _writer_task
    try:
        if _writer_task is not None:
            async with asyncio.timeout(1):
                await _writer_task
    except TimeoutError:
        logger.warning("Diagnostic writer did not finish before shutdown")
    finally:
        _pending_events.clear()
        _writer_task = None


async def diagnostic_retention_loop() -> None:
    """Remove expired diagnostics independently of debug activity."""
    while True:
        try:
            async with AsyncSessionFactory() as db:
                settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
                await db.execute(
                    delete(DiagnosticEvent).where(
                        DiagnosticEvent.created_at
                        < datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
                    )
                )
                await prune_diagnostic_events(db, settings.debug_storage_budget_bytes)
                await db.commit()
        except Exception as exc:
            logger.error("Could not remove expired diagnostic events (%s)", type(exc).__name__)
        await asyncio.sleep(3_600)

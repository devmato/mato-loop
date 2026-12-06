from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import AgentRun, ChatSession, DiagnosticEvent, UserAccount
from mato_loop_backend.settings import GeneralSettings, SettingsStore

logger = logging.getLogger("mato_loop_backend.diagnostics")
RETENTION_DAYS = 14
# ponytail: process-wide cap; add per-user queues only if diagnostics throughput needs it.
MAX_PENDING_EVENTS = 1_000
_pending_events: deque[tuple[tuple[Any, ...], dict[str, Any]]] = deque()
_writer_task: asyncio.Task[None] | None = None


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
            # Share the lock with budget changes and other diagnostic writers across processes.
            settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
            budget = settings.debug_storage_budget_bytes
            payload = payload or {}
            encoded = json.dumps(payload, ensure_ascii=False, default=str).encode()
            size = len(encoded)
            stored = await db.scalar(select(func.coalesce(func.sum(DiagnosticEvent.payload_bytes), 0)))
            if size > budget:
                # Do not let a single oversized event evict history, even for its metadata.
                encoded = json.dumps({
                    "truncated": True, "originalBytes": size, "availableKeys": sorted(payload),
                }, ensure_ascii=False).encode()
                size = len(encoded)
                if stored + size > budget:
                    return
            db.add(DiagnosticEvent(
                user_id=user_id,
                session_id=session_id,
                run_id=run_id,
                component=component,
                event_type=event_type,
                correlation_id=str(correlation_id) if correlation_id is not None else None,
                payload=json.loads(encoded),
                payload_bytes=size,
                created_at=occurred_at or datetime.now(UTC),
            ))
            if stored + size > budget:
                await db.flush()
                await prune_diagnostic_events(db, budget, excess_bytes=stored + size - budget)
            await db.commit()
    except Exception as exc:
        logger.error(
            "Could not persist diagnostic event %s (%s)", event_type, type(exc).__name__
        )


def schedule_diagnostic_event(*args: Any, **kwargs: Any) -> None:
    """Record diagnostics outside the agent's critical path."""
    global _writer_task
    if len(_pending_events) >= MAX_PENDING_EVENTS:
        logger.warning("Diagnostic event dropped because the pending limit was reached")
        return
    kwargs["occurred_at"] = datetime.now(UTC)
    _pending_events.append((args, kwargs))
    if _writer_task is None or _writer_task.done():
        _writer_task = asyncio.create_task(_write_pending_events())


async def _write_pending_events() -> None:
    # Queue before checkout: the database already serializes diagnostic writes.
    while _pending_events:
        args, kwargs = _pending_events.popleft()
        await record_diagnostic_event(*args, **kwargs)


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

"""Retry cleanup of registered computer data after its session is purged."""

import logging
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution.client import ExecutionClientError
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.models import ChatSession, ComputerSessionData, ExecutionAgent

logger = logging.getLogger(__name__)
BROWSER_PROFILE = "browserProfile"


async def register_session_data(kind: str, owner_id: UUID, session_id: UUID, agent_id: UUID) -> None:
    async with AsyncSessionFactory() as db, db.begin():
        session = await db.scalar(select(ChatSession.id).where(
            ChatSession.id == session_id, ChatSession.user_id == owner_id, ChatSession.delete_at.is_(None),
        ).with_for_update(read=True))
        if session is None:
            raise ExecutionClientError("session.notFound")
        await db.execute(insert(ComputerSessionData).values(
            kind=kind, session_id=session_id, owner_id=owner_id, agent_id=agent_id, live_session_id=session_id,
        ).on_conflict_do_nothing())


async def process_pending() -> None:
    from mato_loop_backend.execution.browsers import PROFILE_OPERATION, browser_coordinator

    connected = execution_agent_connections.connected_with(PROFILE_OPERATION)
    if not connected:
        return
    async with AsyncSessionFactory() as db:
        rows = list(await db.scalars(select(ComputerSessionData).join(
            ExecutionAgent,
            (ExecutionAgent.id == ComputerSessionData.agent_id)
            & (ExecutionAgent.user_id == ComputerSessionData.owner_id),
        ).where(
            ComputerSessionData.kind == BROWSER_PROFILE,
            ComputerSessionData.live_session_id.is_(None),
            ComputerSessionData.agent_id.in_(connected),
            ExecutionAgent.revoked_at.is_(None),
        ).order_by(ComputerSessionData.last_attempt_at.asc().nulls_first()).limit(20)))
        if not rows:
            return
        await db.commit()
        for row in rows:
            try:
                async with browser_coordinator.profile_guard(row.session_id):
                    await browser_coordinator.delete_profile_on_agent(row.owner_id, row.session_id, row.agent_id)
            except ExecutionClientError as exc:
                row.last_attempt_at = datetime.now(UTC)
                logger.info("Computer data cleanup remains pending: computer=%s code=%s", row.agent_id, exc.code)
            else:
                await db.delete(row)
            await db.commit()

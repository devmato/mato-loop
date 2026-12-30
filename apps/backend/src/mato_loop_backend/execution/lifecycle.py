"""Coordinate WebSocket registration and revocation of live computer access."""

import asyncio
from uuid import UUID
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution import execution_agent_connections, transfer_tickets
from mato_loop_backend.execution.provisioning import allowed_agents
from mato_loop_backend.group_access import GroupAccess
from mato_loop_backend.models import ExecutionAgent
from mato_loop_backend.settings import GeneralSettings

_registration_locks: WeakValueDictionary[UUID, asyncio.Lock] = WeakValueDictionary()


def registration_lock(agent_id: UUID) -> asyncio.Lock:
    return _registration_locks.setdefault(agent_id, asyncio.Lock())


async def _revoke_live_capabilities(agent_id: UUID) -> None:
    # Handshakes acquire this lock before the row lock. Release DB locks before waiting.
    async with registration_lock(agent_id):
        try:
            await execution_agent_connections.close(agent_id)
        finally:
            transfer_tickets.revoke_owner(agent_id)


async def _finish_revocation(task: asyncio.Task[None]) -> None:
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


async def commit_and_revoke_live_capabilities(db: AsyncSession, agent_id: UUID) -> None:
    async def cleanup() -> None:
        await db.commit()
        await _revoke_live_capabilities(agent_id)

    await _finish_revocation(asyncio.create_task(cleanup()))


async def disconnect_disabled(settings: GeneralSettings, *, access: dict[UUID, GroupAccess] | None = None) -> None:
    async def cleanup() -> None:
        # Include in-flight registrations, not just sockets visible in the registry.
        async with AsyncSessionFactory() as db:
            denied = ~allowed_agents(settings)
            if access is not None:
                personal = [owner for owner, group in access.items() if not group.allows("personalComputers")]
                integrated = [owner for owner, group in access.items() if not group.allows("integratedComputer")]
                denied = (
                    (denied & ExecutionAgent.user_id.in_(list(access)))
                    | (ExecutionAgent.user_id.in_(personal) & ~ExecutionAgent.integrated)
                    | (ExecutionAgent.user_id.in_(integrated) & ExecutionAgent.integrated)
                )
            statement = select(ExecutionAgent.id).where(ExecutionAgent.revoked_at.is_(None), denied)
            ids = list(await db.scalars(statement))
        await asyncio.gather(*(_revoke_live_capabilities(agent_id) for agent_id in ids))

    await _finish_revocation(asyncio.create_task(cleanup()))

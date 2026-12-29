from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import HTTPConnection

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.changes import ChangeTrackingSession
from mato_loop_backend.diagnostics.timing import TimedQueuePool, install_sql_timing

runtime_config = get_runtime_config()


def create_pool(*, interactive: bool = False, **options):
    # Keep the existing 15-connection ceiling. Agents cannot borrow the three
    # slots needed for navigation, even while every turn holds a transaction.
    pool = create_async_engine(
        runtime_config.database_url, pool_pre_ping=True, poolclass=TimedQueuePool,
        pool_size=3 if interactive else 5, max_overflow=0 if interactive else 7, **options,
    )
    install_sql_timing(pool.sync_engine)
    return pool


engine = create_pool()
view_engine = create_pool(interactive=True)
AsyncSessionFactory = async_sessionmaker(engine, expire_on_commit=False, sync_session_class=ChangeTrackingSession)


def interactive_read(endpoint):
    # Login is a router-level dependency, before any endpoint dependencies.
    # Mark the registered handler so the same session covers auth and history.
    endpoint.interactive_read = True
    return endpoint


async def get_db_session(connection: HTTPConnection) -> AsyncIterator[AsyncSession]:
    options = {"bind": view_engine} if getattr(connection.scope.get("endpoint"), "interactive_read", False) else {}
    async with AsyncSessionFactory(**options) as session:
        yield session

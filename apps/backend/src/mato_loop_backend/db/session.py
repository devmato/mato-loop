from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.changes import ChangeTrackingSession
from mato_loop_backend.diagnostics.timing import TimedQueuePool, install_sql_timing

runtime_config = get_runtime_config()

engine = create_async_engine(runtime_config.database_url, pool_pre_ping=True, poolclass=TimedQueuePool)
install_sql_timing(engine.sync_engine)
AsyncSessionFactory = async_sessionmaker(engine, expire_on_commit=False, sync_session_class=ChangeTrackingSession)


async def get_db_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionFactory() as session:
        yield session

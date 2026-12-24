import runpy
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from mato_loop_backend.config import get_runtime_config


async def test_voice_upgrade_preserves_transcript_and_source_session(request):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires development PostgreSQL")

    versions = Path(__file__).parents[1] / "alembic/versions"
    migration = runpy.run_path(versions / "2825525631c0_simplify_voice_storage.py")

    def upgrade(db):
        db.execute(text("SET LOCAL search_path TO pg_temp"))
        db.execute(text("CREATE TEMP TABLE messages (id int PRIMARY KEY, content text)"))
        db.execute(text("CREATE TEMP TABLE voice_items (message_id int REFERENCES messages ON DELETE CASCADE)"))
        db.execute(text("CREATE TEMP TABLE chat_sessions (id int PRIMARY KEY)"))
        db.execute(text("""CREATE TEMP TABLE voice_delegations (
            source_session_id int, work_session_id int
            CONSTRAINT fk_voice_delegations_work_session_id_chat_sessions REFERENCES chat_sessions
        )"""))
        db.execute(text("INSERT INTO messages VALUES (1, 'Transcript')"))
        db.execute(text("INSERT INTO voice_items VALUES (1)"))
        db.execute(text("INSERT INTO chat_sessions VALUES (1), (2)"))
        db.execute(text("INSERT INTO voice_delegations VALUES (1, 2)"))
        with Operations.context(MigrationContext.configure(db)):
            migration["upgrade"]()
        assert db.execute(text("""SELECT content, source_session_id
            FROM messages CROSS JOIN voice_delegations WHERE messages.id = 1""")).one() == ("Transcript", 1)

    engine = create_async_engine(get_runtime_config().database_url)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(upgrade)
    finally:
        await engine.dispose()

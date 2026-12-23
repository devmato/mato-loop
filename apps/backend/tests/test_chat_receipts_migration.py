import json
import runpy
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from mato_loop_backend.config import get_runtime_config


async def test_chat_receipts_upgrade_preserves_history_and_never_guesses_bindings(request):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires development PostgreSQL")
    migration = runpy.run_path(Path(__file__).parents[1] / "alembic/versions/8618050cf81f_normalize_chat_receipts.py")
    page = {"hasMore": True, "nextCursor": {"id": str(uuid4()), "updatedAt": "2026-01-01T00:00:00+00:00"}}
    end = {"hasMore": False, "nextCursor": None}
    snapshot = {"content": '{"memoryOverview": []}', "memory_count": 0}
    ids = [str(uuid4())]
    rows = [
        ("user", "Request", {"memoryContext": snapshot}),
        ("user", "Retry", {"memoryContext": {**snapshot, "overview": end}}),
        ("user", "Ambiguous", {"memoryContext": snapshot}),
        ("assistant", "Answer", {"runId": "1", "memoryOverview": page}),
        ("assistant", "Retry", {"runId": "2", "memoryOverview": page}),
        ("assistant", "First", {"runId": "3", "memoryOverview": page}),
        ("assistant", "Second", {"runId": "3", "memoryOverview": end}),
        ("tool", '{"filesBasePath": "skills/copy"}', {"toolName": "load_skill", "skillLoad": {"ownerId": None}}),
        ("tool", "Reference", {"toolName": "read", "skillReferenceRead": {"path": "skills/copy/file"}}),
        ("tool", "Search", {"toolName": "search_tools", "toolDiscovery": {
            "tools": {"mcp_old": ids, "mcp_current": ids, "calendar": ids}, "catalogNames": {"mcp_current": "lookup"},
        }}),
        ("tool", '{"loaded": true}', {"toolName": "load_skill", "skillLoad": {"ownerId": None}}),
    ]
    messages = [(role, body, {"_matoloop": {**host, "contextUpdates": [{"wire": "sent"}]}}) for role, body, host in rows]
    expected = deepcopy(messages)
    expected[0][2]["_matoloop"]["memoryContext"] = {**snapshot, "overview": page}
    expected[7][2]["_matoloop"]["skillLoad"]["inactive"] = True
    expected[8][2]["_matoloop"]["skillReferenceRead"]["inactive"] = True
    discovery = expected[9][2]["_matoloop"]["toolDiscovery"]
    discovery["inactiveTools"] = {"mcp_old": discovery["tools"].pop("mcp_old")}

    def migrate(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()
            migration["upgrade"]()
            migration["downgrade"]()

    engine = create_async_engine(get_runtime_config().database_url)
    try:
        async with engine.connect() as db:
            await db.execute(text("SET LOCAL search_path TO pg_temp"))
            await db.execute(text("CREATE TEMP TABLE agent_runs (id int, session_id int, input_message_id int)"))
            await db.execute(text("INSERT INTO agent_runs VALUES (1, 1, 0), (2, 1, 1), (3, 1, 2)"))
            await db.execute(text("CREATE TEMP TABLE messages (id int, session_id int, role text, content text, "
                                  "provider_data jsonb, error_code text)"))
            await db.execute(text("INSERT INTO messages VALUES (:id, 1, :role, :body, CAST(:data AS jsonb), NULL)"), [
                {"id": i, "role": role, "body": body, "data": json.dumps(data)}
                for i, (role, body, data) in enumerate(messages)
            ])
            await db.run_sync(migrate)
            assert (await db.execute(text("SELECT role, content, provider_data FROM messages ORDER BY id"))).all() == expected
    finally:
        await engine.dispose()

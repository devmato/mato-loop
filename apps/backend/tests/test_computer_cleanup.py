from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.execution import browsers, cleanup
from mato_loop_backend.execution.client import ExecutionClientError
from mato_loop_backend.models import ComputerSessionData


async def test_profile_cleanup_retries_the_same_computer_until_confirmed(monkeypatch):
    row = ComputerSessionData(
        kind=cleanup.BROWSER_PROFILE, session_id=uuid4(), owner_id=uuid4(), agent_id=uuid4(),
    )
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalars.return_value = [row]
    monkeypatch.setattr(cleanup, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(cleanup.execution_agent_connections, "connected_with", lambda _: [])
    remove = AsyncMock(side_effect=[ExecutionClientError("executionAgent.timeout"), None])
    monkeypatch.setattr(browsers.browser_coordinator, "delete_profile_on_agent", remove)

    await cleanup.process_pending()
    db.scalars.assert_not_awaited()
    monkeypatch.setattr(cleanup.execution_agent_connections, "connected_with", lambda _: [row.agent_id])
    await cleanup.process_pending()
    db.delete.assert_not_awaited()
    assert row.last_attempt_at is not None

    await cleanup.process_pending()
    db.delete.assert_awaited_once_with(row)
    assert [call.args for call in remove.await_args_list] == [(row.owner_id, row.session_id, row.agent_id)] * 2

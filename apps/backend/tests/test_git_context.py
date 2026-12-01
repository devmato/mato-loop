import json
from unittest.mock import AsyncMock
from uuid import uuid4

from mato_loop_backend.agent.git_context import (
    assigned_checkout,
    confirm_assigned_checkout,
    working_directory_repository,
)
from mato_loop_backend.execution import ExecutionClient, ExecutionClientError, WorkspaceStatResult
from mato_loop_backend.models import ChatSession, ExecutionAgent
from mato_loop_backend.permissions.policy import PermissionDecision


async def test_confirmed_project_checkout_survives_switching_computers():
    owner, agent_id = uuid4(), uuid4()
    session = ChatSession(id=uuid4(), user_id=owner, coding_workspace={
        "mode": "local", "executionAgentId": str(agent_id), "path": "/repo", "repository": "/repo",
    })
    db = AsyncMock()
    db.scalar.return_value = session.id
    db.get.return_value = ExecutionAgent(id=agent_id, user_id=owner, alias="Mac")
    assert await assigned_checkout(db, session) is None
    await confirm_assigned_checkout(db, session, agent_id, "/repo")
    session.preferred_execution_agent_id = uuid4()
    session.current_directory = "/scratch"
    result = await assigned_checkout(db, session)
    assert (result["executionAgentId"], result["checkout"]) == (str(agent_id), "/repo")


async def test_workspace_probe_never_reads_an_unauthorized_marker_and_rechecks_cached_evidence(monkeypatch):
    client = ExecutionClient(uuid4(), frozenset({"filesystem.stat", "git.repository"}), "/repo/src")
    db = AsyncMock()
    denied = {"/repo/.git"}

    async def authorize(request):
        path = json.loads(request.resource_scope)["path"]
        return PermissionDecision.DENY if path in denied else PermissionDecision.ALLOW

    async def request(self, operation, arguments, _model, *, timeout):
        path = arguments["path"]
        assert operation == "filesystem.stat" and path not in denied
        if path != "/repo/.git":
            raise ExecutionClientError("file.pathNotFound")
        return WorkspaceStatResult(path=path, kind="file", size=30, modifiedAt=0.0)

    remote = AsyncMock(side_effect=request)
    monkeypatch.setattr(ExecutionClient, "request", lambda *args, **kwargs: remote(*args, **kwargs))
    assert await working_directory_repository(db, client, authorize, {}) == (None, False)
    denied.clear()
    cache = {}
    assert await working_directory_repository(db, client, authorize, cache) == ("/repo", True)
    remote.reset_mock()
    denied.add("/repo/.git")
    assert await working_directory_repository(db, client, authorize, cache) == (None, False)
    remote.assert_not_awaited()

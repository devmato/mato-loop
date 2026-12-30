import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_native_subagent_integration import native_database as native_database

from mato_loop_backend import group_access
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import execution_agents
from mato_loop_backend.execution import provisioning
from mato_loop_backend.models import ChatSession, ExecutionAgent, PermissionGrant, Project
from mato_loop_backend.permissions.policy import execution_directory_scope
from mato_loop_backend.settings import GeneralSettings, SettingsStore


async def test_private_manifest_keeps_one_identity_per_owner_and_retires_used_tokens(monkeypatch, tmp_path):
    owners = [uuid4(), uuid4()]
    settings = GeneralSettings(integratedComputerEnabled=True)
    agents = []
    db = MagicMock()
    db.add.side_effect = agents.append
    active = set()
    db.execute = AsyncMock(side_effect=lambda _: list(zip(owners, ("Viktor", "Anna"), strict=False)))
    db.scalars = AsyncMock(side_effect=[agents, active] * 7)
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = db
    monkeypatch.setattr(provisioning, "AsyncSessionFactory", factory)
    monkeypatch.setattr(provisioning, "CONTROL", tmp_path)
    monkeypatch.setattr(provisioning, "_pinned", set())
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))

    path = tmp_path / "agents.json"
    await provisioning.reconcile()
    initial = json.loads(path.read_bytes())
    assert path.stat().st_mode & 0o077 == 0
    assert all(agent.integrated and agent.alias == "MatoLoop" for agent in agents)
    assert [entry["userId"] for entry in initial] == list(map(str, owners))
    assert [entry["username"] for entry in initial] == ["Viktor", "Anna"]
    assert all(not entry["wake"] and entry["idleSeconds"] == 1800 and "pairingToken" not in entry for entry in initial)
    settings.integrated_computer_idle_minutes = 0
    await provisioning.reconcile()
    initial = json.loads(path.read_bytes())
    assert initial[0]["pairingToken"] != initial[1]["pairingToken"]
    await provisioning.reconcile()
    assert json.loads(path.read_bytes()) == initial

    agents[0].token_hash = "paired"
    agents[1].registration_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await provisioning.reconcile()
    paired, expired = json.loads(path.read_bytes())
    assert paired == {
        "userId": str(owners[0]), "username": "Viktor", "agentId": initial[0]["agentId"],
        "idleSeconds": 0, "wake": False,
    }
    assert expired["pairingToken"] != initial[1]["pairingToken"]
    settings.integrated_computer_idle_minutes = 10
    active.add(agents[0].id)
    await provisioning.reconcile()
    busy, idle = json.loads(path.read_bytes())
    assert busy == paired and idle["idleSeconds"] == 600
    assert "pairingToken" not in idle and agents[1].registration_token_hash is None
    with monkeypatch.context() as policy:
        policy.setattr(group_access, "group_access_map", AsyncMock(return_value={
            owners[0]: group_access.NO_ACCESS, owners[1]: group_access.FULL_ACCESS,
        }))
        await provisioning.reconcile()
        assert json.loads(path.read_bytes()) == [idle]
    settings.integrated_computer_enabled = False
    await provisioning.reconcile()
    assert json.loads(path.read_bytes()) == []
    settings.integrated_computer_enabled = True
    owners.pop()
    active.clear()
    await provisioning.reconcile()
    assert json.loads(path.read_bytes()) == [{**paired, "idleSeconds": 600}]


async def test_reset_keeps_bindings_but_retires_access_and_only_the_target_paths(native_database, monkeypatch):
    user, other = native_database.user, native_database.agent
    monkeypatch.setattr(execution_agents, "launcher_status", lambda: "online")
    async with native_database.factory() as db:
        await SettingsStore.save(db, GeneralSettings(integratedComputerEnabled=True))
        agent = ExecutionAgent(user_id=user.id, alias="Integrated", integrated=True, token_hash="old", token_is_legacy=False)
        db.add(agent)
        await db.flush()
        key = str(agent.id)
        project = Project(user_id=user.id, name="Example", default_execution_agent_id=agent.id, default_current_directory="/old")
        chat = ChatSession(user_id=user.id, preferred_execution_agent_id=agent.id, current_directory="/old",
                           coding_workspace={"executionAgentId": str(other.id), "path": "/keep"})
        switched = ChatSession(user_id=user.id, preferred_execution_agent_id=other.id, current_directory="/keep",
                               coding_workspace={"executionAgentId": key}, workspace_mode="worktree",
                               computer_directories={key: "/old", str(other.id): "/keep"})
        db.add_all([project, chat, switched])
        await db.flush()
        for computer in (agent, other):
            db.add(PermissionGrant(session_id=chat.id, capability="execution.directory", resource_type="execution_directory",
                                   resource_scope=execution_directory_scope(computer.id, "/workspace")))
        await db.commit()
        payload = execution_agents.ResetComputerRequest(confirmation="ZURÜCKSETZEN", revision=agent.revision)
        result = await execution_agents.reset_integrated_computer(agent.id, payload, user, db)
        assert result["resetPending"] and result["id"] == key and agent.token_hash is None
        with pytest.raises(ApiError, match="executionAgent.resetConflict"):
            await execution_agents.reset_integrated_computer(agent.id, payload, user, db)
        for row in (chat, switched, project):
            await db.refresh(row)
        assert chat.preferred_execution_agent_id == project.default_execution_agent_id == agent.id
        assert chat.current_directory is project.default_current_directory is None
        assert switched.current_directory == chat.coding_workspace["path"] == "/keep"
        assert switched.coding_workspace is None and switched.computer_directories == {str(other.id): "/keep"}
        assert list(await db.scalars(select(PermissionGrant.resource_scope))) == [execution_directory_scope(other.id, "/workspace")]
        manifest = await provisioning._manifest(db, [])
        assert manifest[0]["resetRevision"] == agent.revision and manifest[0]["wake"] and manifest[0]["pairingToken"]
        assert await provisioning._manifest(db, manifest) == manifest


async def test_concurrent_wakes_share_one_start_and_wait_for_registration(monkeypatch, tmp_path):
    agent = ExecutionAgent(id=uuid4(), user_id=uuid4(), integrated=True)
    db = AsyncMock()
    db.scalar.return_value = agent
    settings = GeneralSettings(integratedComputerEnabled=True)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(provisioning, "CONTROL", tmp_path)
    connections = Mock()
    connections.snapshot.return_value = None
    connections.is_connected.return_value = False
    monkeypatch.setattr(provisioning, "execution_agent_connections", connections)
    start = AsyncMock()
    monkeypatch.setattr(provisioning, "reconcile", start)
    assert not await provisioning.ensure_awake(db, agent)
    assert provisioning.power_state(agent.id) == "offline"
    (tmp_path / "heartbeat").touch()
    assert provisioning.power_state(agent.id) == "sleeping"
    start.assert_not_awaited()
    requests = [asyncio.create_task(provisioning.ensure_awake(db, agent)) for _ in range(2)]
    await asyncio.sleep(0)
    assert provisioning.power_state(agent.id) == "starting"
    start.assert_awaited_once()
    connections.snapshot.return_value = frozenset({"filesystem.resolve"})
    connections.is_connected.return_value = True
    provisioning.wake_registered(agent.id)
    assert await asyncio.gather(*requests) == [True, True]
    assert provisioning.power_state(agent.id) == "connected" and agent.id not in provisioning._waking

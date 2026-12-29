import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

from mato_loop_backend.execution import provisioning
from mato_loop_backend.models import ExecutionAgent
from mato_loop_backend.settings import GeneralSettings, SettingsStore


async def test_private_manifest_keeps_one_identity_per_owner_and_retires_used_tokens(monkeypatch, tmp_path):
    owners = [uuid4(), uuid4()]
    settings = GeneralSettings(integratedComputerEnabled=True)
    agents = []
    db = MagicMock()
    db.add.side_effect = agents.append
    active = set()
    db.scalars = AsyncMock(side_effect=[owners, agents, active] * 6)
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
    assert paired == {"userId": str(owners[0]), "agentId": initial[0]["agentId"], "idleSeconds": 0, "wake": False}
    assert expired["pairingToken"] != initial[1]["pairingToken"]
    settings.integrated_computer_idle_minutes = 10
    active.add(agents[0].id)
    await provisioning.reconcile()
    busy, idle = json.loads(path.read_bytes())
    assert busy == paired and idle["idleSeconds"] == 600
    assert "pairingToken" not in idle and agents[1].registration_token_hash is None
    settings.integrated_computer_enabled = False
    await provisioning.reconcile()
    assert json.loads(path.read_bytes()) == []
    settings.integrated_computer_enabled = True
    owners.pop()
    active.clear()
    await provisioning.reconcile()
    assert json.loads(path.read_bytes()) == [{**paired, "idleSeconds": 600}]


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

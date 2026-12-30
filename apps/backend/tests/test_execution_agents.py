import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import Response, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import group_access
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import execution_agents as execution_agents_route
from mato_loop_backend.api.routes.execution_agents import (
    DefaultExecutionAgentRequest,
    ExecutionAgentRequest,
    ExecutionAgentUpdateRequest,
    MaintenanceCompletion,
    MaintenanceRequest,
    PairExecutionAgentRequest,
    PairingTokenRequest,
    _agent_payload,
    _register_snapshot,
    complete_execution_agent_maintenance,
    create_execution_agent,
    create_execution_agent_pairing_token,
    execution_agent_pairing_policy,
    pair_execution_agent,
    set_default_execution_agent,
    start_execution_agent_maintenance,
    unpair_execution_agent,
    update_execution_agent,
)
from mato_loop_backend.execution import ExecutionAgentError, HelloMessage, lifecycle, maintenance
from mato_loop_backend.models import ExecutionAgent, UserAccount
from mato_loop_backend.security import hash_token
from mato_loop_backend.settings import GeneralSettings, SettingsStore, UserPreferences


@pytest.fixture
def preferences():
    return UserPreferences()


@pytest.fixture(autouse=True)
def general_settings(monkeypatch, preferences):
    settings = GeneralSettings()
    documents = {GeneralSettings: settings, UserPreferences: preferences}

    async def load(db, model, **kwargs):
        return documents[model]

    monkeypatch.setattr(SettingsStore, "load", load)
    return settings


def _user() -> UserAccount:
    return UserAccount(id=uuid4(), username="test", password_hash="hash")


def _agent(**values) -> ExecutionAgent:
    now = datetime.now(UTC)
    defaults = {
        "id": uuid4(),
        "user_id": uuid4(),
        "alias": "Desktop",
        "integrated": False,
        "computer_name": None,
        "agent_version": None,
        "platform": None,
        "token_hash": None,
        "token_is_legacy": None,
        "registration_token_hash": None,
        "registration_expires_at": None,
        "operations": [],
        "home_directory": None,
        "home_filesystem_policy": "auto",
        "external_filesystem_policy": "ask",
        "home_shell_enabled": True,
        "external_shell_enabled": True,
        "revision": 1,
        "last_connected_at": None,
        "revoked_at": None,
        "created_at": now,
        "updated_at": now,
    }
    return ExecutionAgent(**(defaults | values))


@pytest.mark.parametrize("alias, computer_name", [("Desktop", "host"), ("", "host"), ("", None)])
def test_payload_exposes_computer_metadata_and_policies(alias, computer_name) -> None:
    agent = _agent(alias=alias, home_directory="/home/user", computer_name=computer_name, agent_version="1")

    payload = _agent_payload(agent)

    assert payload["homeDirectory"] == "/home/user"
    assert payload["computerName"] == computer_name
    assert (payload["alias"], payload["displayName"]) == (
        alias, alias or computer_name or f"Computer {str(agent.id)[:8]}",
    )
    assert payload["agentVersion"] == "1"
    assert payload["homeFilesystemPolicy"] == "auto"
    assert payload["externalFilesystemPolicy"] == "ask"
    assert payload["homeShellEnabled"] is True
    assert payload["externalShellEnabled"] is True


def test_execution_agent_model_has_policy_constraints() -> None:
    assert ExecutionAgent.__table__.c.token_hash.nullable is True
    assert ExecutionAgent.__table__.c.registration_token_hash.unique is True
    assert {
        constraint.name for constraint in ExecutionAgent.__table__.constraints
    } >= {
        "ck_execution_agents_registration_complete",
        "ck_execution_agents_durable_token_classified",
        "ck_execution_agents_credential_state_exclusive",
    }
    assert "alias" in ExecutionAgent.__table__.c
    assert {
        "ck_execution_agents_home_filesystem_policy_valid",
        "ck_execution_agents_external_filesystem_policy_valid",
    } <= {constraint.name for constraint in ExecutionAgent.__table__.constraints}
    assert ExecutionAgent.__table__.c.home_shell_enabled.default.arg is True
    assert ExecutionAgent.__table__.c.external_shell_enabled.default.arg is True
    assert ExecutionAgent.__table__.c.operations.type.compile(
        dialect=postgresql.dialect()
    ) == "JSONB"


@pytest.mark.parametrize("values, expected_alias", [({"alias": " Desktop "}, "Desktop"), ({}, ""), ({"alias": "  "}, "")])
async def test_create_returns_hash_only_pending_pairing_envelope(values, expected_alias) -> None:
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    response_headers = Response()

    async def assign_server_values() -> None:
        agent = db.add.call_args.args[0]
        agent.id = uuid4()
        agent.revision = 1
        agent.operations = []
        agent.created_at = datetime.now(UTC)
        agent.updated_at = datetime.now(UTC)

    db.flush.side_effect = assign_server_values

    result = await create_execution_agent(
        ExecutionAgentRequest(**values), user, db, response_headers
    )
    stored = db.add.call_args.args[0]

    assert result["agent"]["alias"] == expected_alias
    assert result["agent"]["integrated"] is False
    assert result["agent"]["displayName"] == (expected_alias or f"Computer {str(stored.id)[:8]}")
    assert result["agent"]["pairingState"] == "pending"
    assert result["pairingToken"]
    assert "token" not in result
    assert result["websocketUrl"] == "/api/execution-agents/connect"
    assert stored.token_hash is None
    assert stored.token_is_legacy is None
    assert stored.home_shell_enabled is True
    assert stored.external_shell_enabled is True
    assert stored.registration_token_hash == hash_token(result["pairingToken"])
    assert result["pairingTokenExpiresAt"] == stored.registration_expires_at
    assert response_headers.headers["cache-control"] == "no-store"
    db.commit.assert_awaited_once()


@pytest.fixture(params=["instance", "group"])
def personal_computers_disabled(general_settings, monkeypatch, request):
    user = _user()
    if request.param == "instance":
        general_settings.personal_computers_allowed = False
    else:
        access = group_access.GroupAccess(integratedComputer=True)
        monkeypatch.setattr(group_access, "group_access_map", AsyncMock(return_value={user.id: access}))
    return user


async def test_personal_computer_policy_blocks_creation_and_pending_pairing(personal_computers_disabled) -> None:
    user = personal_computers_disabled
    agent = _agent(
        user_id=user.id,
        registration_token_hash=hash_token("pending"),
        registration_expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    with pytest.raises(ApiError, match="executionAgent.disabled"):
        await create_execution_agent(ExecutionAgentRequest(), user, db, Response())
    with pytest.raises(ApiError, match="executionAgent.pairingTokenInvalid"):
        await pair_execution_agent(
            PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="a" * 64),
            db, "Bearer pending",
        )
    db.add.assert_not_called()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("alias, integrated", [("Laptop", False), ("  ", False), ("Container", True)])
async def test_update_changes_alias_policies_and_shell_switches(alias, integrated, general_settings) -> None:
    user = _user()
    general_settings.integrated_computer_enabled = integrated
    agent = _agent(user_id=user.id, token_hash="a" * 64, token_is_legacy=False, computer_name="host")
    agent.integrated = integrated
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent

    result = await update_execution_agent(
        agent.id,
        ExecutionAgentUpdateRequest(
            alias=alias,
            externalFilesystemPolicy="deny",
            externalShellEnabled=False,
        ),
        user,
        db,
    )

    assert (result["alias"], result["displayName"]) == (alias.strip(), alias.strip() or "host")
    assert result["externalFilesystemPolicy"] == "deny"
    assert result["externalShellEnabled"] is False
    db.commit.assert_awaited_once()


async def test_pairing_policy_and_duration_validation() -> None:
    assert await execution_agent_pairing_policy(_user()) == {
        "defaultDurationSeconds": 1800,
        "maximumDurationSeconds": 86400,
    }
    assert ExecutionAgentRequest(alias="Agent").pairing_token_duration_seconds == 1800
    assert ExecutionAgentRequest(alias="Agent").home_shell_enabled is True
    assert ExecutionAgentRequest(alias="Agent").external_shell_enabled is True
    assert PairingTokenRequest(pairingTokenDurationSeconds=86400)
    assert ExecutionAgentUpdateRequest(alias=None).alias is None
    with pytest.raises(ValidationError):
        ExecutionAgentRequest(alias="x" * 161)
    with pytest.raises(ValidationError):
        ExecutionAgentRequest(alias="Agent", pairingTokenDurationSeconds=1799)
    with pytest.raises(ValidationError):
        PairingTokenRequest(pairingTokenDurationSeconds=86401)
    with pytest.raises(ValidationError):
        PairExecutionAgentRequest(protocolVersion=2, agentId=uuid4(), accessKeyHash="A" * 64)
    with pytest.raises(ValidationError):
        PairExecutionAgentRequest(agentId=uuid4(), accessKeyHash="a" * 64)
    with pytest.raises(ValidationError):
        PairExecutionAgentRequest(
            protocolVersion=2, agentId=uuid4(), accessKeyHash="a" * 64, unexpected=True
        )
    with pytest.raises(ValidationError):
        ExecutionAgentRequest(alias="Agent", homeShellEnabled="deny")


@pytest.mark.parametrize("integrated", [False, True])
async def test_pair_once_and_idempotent_retry(agent_signing_dir, general_settings, integrated) -> None:
    general_settings.integrated_computer_enabled = integrated
    general_settings.personal_computers_allowed = not integrated
    pairing_token = "pair-once"
    access_key_hash = hash_token("locally generated access key")
    agent = _agent(
        integrated=integrated,
        pending_reset_revision=1 if integrated else None,
        registration_token_hash=hash_token(pairing_token),
        registration_expires_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    payload = PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash=access_key_hash)

    response = await pair_execution_agent(payload, db, f"Bearer {pairing_token}")

    assert response.status_code == 204
    public_key = response.headers["X-MatoLoop-Signing-Key"]
    assert len(bytes.fromhex(public_key)) == 32
    assert (agent_signing_dir / "signing.key").stat().st_mode & 0o777 == 0o600
    assert agent.signing_required is True
    assert agent.token_hash == access_key_hash
    assert agent.token_is_legacy is False
    assert agent.registration_token_hash is None
    assert agent.registration_expires_at is None
    assert agent.pending_reset_revision is None
    assert agent.revision == 2

    response = await pair_execution_agent(payload, db, "Bearer consumed-token")

    assert response.status_code == 204
    assert response.headers["X-MatoLoop-Signing-Key"] == public_key
    assert agent.revision == 2
    assert db.commit.await_count == 2

    general_settings.integrated_computer_enabled = False
    general_settings.personal_computers_allowed = False
    with pytest.raises(ApiError, match="executionAgent.pairingTokenInvalid"):
        await pair_execution_agent(payload, db, "Bearer consumed-token")


async def test_concurrent_pairing_allows_only_one_access_key(agent_signing_dir) -> None:
    pairing_token = "concurrent-token"
    agent = _agent(
        registration_token_hash=hash_token(pairing_token),
        registration_expires_at=datetime.now(UTC) + timedelta(minutes=30),
    )
    lock = asyncio.Lock()

    class LockedDb:
        async def scalar(self, _statement):
            await lock.acquire()
            return agent

        async def commit(self):
            lock.release()

    results = await asyncio.gather(
        pair_execution_agent(
            PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="a" * 64),
            LockedDb(),
            f"Bearer {pairing_token}",
        ),
        pair_execution_agent(
            PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="b" * 64),
            LockedDb(),
            f"Bearer {pairing_token}",
        ),
        return_exceptions=True,
    )

    assert sum(isinstance(result, Response) for result in results) == 1
    errors = [result for result in results if isinstance(result, ApiError)]
    assert len(errors) == 1
    assert errors[0].code == "executionAgent.alreadyPaired"
    assert agent.token_hash in {"a" * 64, "b" * 64}
    assert agent.revision == 2


async def test_pair_rejects_expired_invalid_and_different_paired_keys() -> None:
    token = "expired-token"
    agent = _agent(
        registration_token_hash=hash_token(token),
        registration_expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    payload = PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="a" * 64)

    with pytest.raises(ApiError) as exc_info:
        await pair_execution_agent(payload, db, f"Bearer {token}")
    assert (exc_info.value.status_code, exc_info.value.code) == (
        410,
        "executionAgent.pairingTokenExpired",
    )

    with pytest.raises(ApiError) as exc_info:
        await pair_execution_agent(payload, db, "Bearer wrong")
    assert (exc_info.value.status_code, exc_info.value.code) == (
        401,
        "executionAgent.pairingTokenInvalid",
    )

    agent.token_hash = "b" * 64
    agent.token_is_legacy = False
    with pytest.raises(ApiError) as exc_info:
        await pair_execution_agent(payload, db, "Bearer wrong")
    assert (exc_info.value.status_code, exc_info.value.code) == (
        409,
        "executionAgent.alreadyPaired",
    )


async def test_normal_paired_key_cannot_rotate_itself() -> None:
    durable_key = "normal-durable-key"
    agent = _agent(
        token_hash=hash_token(durable_key), token_is_legacy=False, revision=8
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent

    with pytest.raises(ApiError) as exc_info:
        await pair_execution_agent(
            PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="c" * 64),
            db,
            f"Bearer {durable_key}",
        )

    assert exc_info.value.code == "executionAgent.alreadyPaired"
    assert agent.token_hash == hash_token(durable_key)
    assert agent.revision == 8
    db.commit.assert_not_awaited()


async def test_pair_migrates_legacy_key_then_revokes_live_capabilities(
    monkeypatch, agent_signing_dir,
) -> None:
    legacy_token = "legacy-durable-key"
    agent = _agent(
        token_hash=hash_token(legacy_token), token_is_legacy=True, revision=8
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    calls = []
    db.commit.side_effect = lambda: calls.append("commit")
    close = AsyncMock(side_effect=lambda _agent_id: calls.append("close"))
    revoke_owner = Mock(side_effect=lambda _agent_id: calls.append("tickets"))
    monkeypatch.setattr(execution_agents_route.execution_agent_connections, "close", close)
    monkeypatch.setattr(lifecycle.transfer_tickets, "revoke_owner", revoke_owner)

    await pair_execution_agent(
        PairExecutionAgentRequest(protocolVersion=2, agentId=agent.id, accessKeyHash="c" * 64),
        db,
        f"Bearer {legacy_token}",
    )

    assert agent.token_hash == "c" * 64
    assert agent.token_is_legacy is False
    assert agent.revision == 9
    db.commit.assert_awaited_once()
    assert calls == ["commit", "close", "tickets"]


async def test_reissue_replaces_pending_token_and_rejects_paired_agent() -> None:
    user = _user()
    old_token_hash = hash_token("old")
    agent = _agent(
        user_id=user.id,
        registration_token_hash=old_token_hash,
        registration_expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    response_headers = Response()

    result = await create_execution_agent_pairing_token(
        agent.id,
        user,
        db,
        response_headers,
        PairingTokenRequest(pairingTokenDurationSeconds=86400),
    )

    assert agent.registration_token_hash != old_token_hash
    assert agent.registration_token_hash == hash_token(result["pairingToken"])
    assert result["agent"]["pairingState"] == "pending"
    assert response_headers.headers["cache-control"] == "no-store"
    assert agent.revision == 2

    agent.token_hash = "d" * 64
    agent.token_is_legacy = False
    with pytest.raises(ApiError) as exc_info:
        await create_execution_agent_pairing_token(
            agent.id, user, db, Response(), None
        )
    assert exc_info.value.code == "executionAgent.alreadyPaired"


async def test_unpair_is_idempotent_and_revokes_live_capabilities(monkeypatch, preferences) -> None:
    user = _user()
    agent = _agent(
        user_id=user.id,
        token_hash="e" * 64,
        token_is_legacy=False,
        revision=4,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    preferences.default_execution_agent_id = agent.id
    save_preferences = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save_preferences)
    calls = []
    db.commit.side_effect = lambda: calls.append("commit")
    close = AsyncMock(side_effect=lambda _agent_id: calls.append("close"))
    revoke_owner = Mock(side_effect=lambda _agent_id: calls.append("tickets"))
    monkeypatch.setattr(execution_agents_route.execution_agent_connections, "close", close)
    monkeypatch.setattr(lifecycle.transfer_tickets, "revoke_owner", revoke_owner)

    result = await unpair_execution_agent(agent.id, user, db)

    assert result["pairingState"] == "unpaired"
    assert result["connected"] is False
    assert agent.token_hash is None
    assert agent.token_is_legacy is None
    assert agent.registration_token_hash is None
    assert agent.revision == 5
    assert preferences.default_execution_agent_id is None
    save_preferences.assert_awaited_once_with(db, preferences, user_id=user.id)
    assert calls == ["commit", "close", "tickets"]

    await unpair_execution_agent(agent.id, user, db)
    assert agent.revision == 5


@pytest.mark.parametrize("integrated", [False, True])
async def test_default_execution_agent_can_be_set_and_cleared(monkeypatch, general_settings, integrated) -> None:
    user = _user()
    general_settings.integrated_computer_enabled = True
    agent = _agent(user_id=user.id, integrated=integrated, token_hash="a" * 64, token_is_legacy=False)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())

    result = await set_default_execution_agent(
        DefaultExecutionAgentRequest(defaultExecutionAgentId=agent.id), user, db
    )
    assert result == {"defaultExecutionAgentId": str(agent.id)}

    result = await set_default_execution_agent(
        DefaultExecutionAgentRequest(defaultExecutionAgentId=None), user, db
    )
    assert result == {"defaultExecutionAgentId": None}


async def test_unpair_cleanup_completes_when_request_is_cancelled(monkeypatch) -> None:
    user = _user()
    agent = _agent(user_id=user.id, token_hash="e" * 64, token_is_legacy=False)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    commit_started = asyncio.Event()
    allow_commit = asyncio.Event()
    calls = []

    async def commit() -> None:
        calls.append("commit-start")
        commit_started.set()
        await allow_commit.wait()
        calls.append("commit-end")

    db.commit.side_effect = commit
    monkeypatch.setattr(
        execution_agents_route.execution_agent_connections,
        "close",
        AsyncMock(side_effect=lambda _agent_id: calls.append("close")),
    )
    monkeypatch.setattr(
        lifecycle.transfer_tickets,
        "revoke_owner",
        lambda _agent_id: calls.append("tickets"),
    )

    task = asyncio.create_task(unpair_execution_agent(agent.id, user, db))
    await commit_started.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert task.done() is False
    allow_commit.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert calls == ["commit-start", "commit-end", "close", "tickets"]


def test_pairing_migration_preserves_rows_on_downgrade() -> None:
    migrations = list(
        (Path(__file__).parents[1] / "alembic" / "versions").glob(
            "*_add_execution_agent_pairing.py"
        )
    )
    assert len(migrations) == 1
    source = migrations[0].read_text(encoding="utf-8")
    assert "DELETE FROM execution_agents" not in source
    assert "SET token_is_legacy = true" in source
    assert "'00000000000000000000000000000000'" in source
    assert "replace(id::text, '-', '')" in source


def test_shell_switch_migration_preserves_explicit_denies() -> None:
    migrations = list(
        (Path(__file__).parents[1] / "alembic" / "versions").glob(
            "*_replace_shell_policies_with_hard_.py"
        )
    )
    assert len(migrations) == 1
    source = migrations[0].read_text(encoding="utf-8")
    assert "home_shell_enabled = home_shell_policy <> 'deny'" in source
    assert "external_shell_enabled = external_shell_policy <> 'deny'" in source


def test_payload_maps_expired_pending_to_unpaired_and_connects_only_paired(
    monkeypatch,
) -> None:
    agent = _agent(
        registration_token_hash=hash_token("expired"),
        registration_expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )
    monkeypatch.setattr(
        execution_agents_route.execution_agent_connections,
        "is_connected",
        lambda _agent_id: True,
    )

    payload = _agent_payload(agent)
    assert payload["pairingState"] == "unpaired"
    assert payload["connected"] is False
    assert "pairingTokenExpiresAt" not in payload

    agent.token_hash = "f" * 64
    agent.token_is_legacy = False
    assert _agent_payload(agent)["connected"] is True


async def test_ws_upgrade_is_persistent_and_rejects_downgrade(monkeypatch) -> None:
    agent = _agent(token_hash="a" * 64, signing_required=False)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(execution_agents_route, "AsyncSessionFactory", lambda: nullcontext(db))
    legacy = HelloMessage(
        type="hello", protocolVersion=1, agentId=agent.id, agentVersion="old", computerName="host",
        platform="linux", operations=["maintenance.start", "shell.run"], homeDirectory="/home/user",
    )
    assert await _register_snapshot(agent.id, agent.token_hash, legacy) == agent.user_id
    assert _agent_payload(agent)["updateRequired"] and agent.operations == ["maintenance.start"]
    signed = legacy.model_copy(update={"protocol_version": 2, "nonce": "ab" * 32})
    assert await _register_snapshot(agent.id, agent.token_hash, signed) == agent.user_id
    assert await _register_snapshot(agent.id, agent.token_hash, legacy) is None
    assert not _agent_payload(agent)["updateRequired"] and "shell.run" in agent.operations


async def test_ws_rechecks_policy_after_authentication(monkeypatch, general_settings) -> None:
    agent = _agent(token_hash=hash_token("access-key"))
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(execution_agents_route, "AsyncSessionFactory", lambda: nullcontext(db))
    authentication = await execution_agents_route._authenticate("access-key")
    assert str(ExecutionAgent.integrated.is_(False)) in str(db.scalar.await_args.args[0])
    general_settings.personal_computers_allowed = False
    hello = HelloMessage(
        type="hello", protocolVersion=1, agentId=agent.id, agentVersion="old", computerName="host",
        platform="linux", operations=[], homeDirectory="/home/user",
    )
    assert await _register_snapshot(*authentication, hello) is None
    db.commit.assert_not_awaited()


async def test_disable_revokes_live_access_even_during_registration(monkeypatch, general_settings) -> None:
    agent_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = [agent_id]
    close, revoke = AsyncMock(), Mock()
    monkeypatch.setattr(lifecycle, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(lifecycle.execution_agent_connections, "close", close)
    monkeypatch.setattr(lifecycle.transfer_tickets, "revoke_owner", revoke)
    attempted = asyncio.Event()
    registration_lock = lifecycle.registration_lock

    def observe_lock(identifier):
        attempted.set()
        return registration_lock(identifier)

    async with registration_lock(agent_id):
        monkeypatch.setattr(lifecycle, "registration_lock", observe_lock)
        task = asyncio.create_task(lifecycle.disconnect_disabled(general_settings))
        await asyncio.wait_for(attempted.wait(), timeout=1)
        close.assert_not_awaited()
    await task
    assert str(~ExecutionAgent.integrated.is_(False)) in str(db.scalars.await_args.args[0])
    close.assert_awaited_once_with(agent_id)
    revoke.assert_called_once_with(agent_id)
    db.commit.assert_not_awaited()


async def test_ws_snapshot_rejects_stale_authenticated_hash(monkeypatch) -> None:
    agent_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    monkeypatch.setattr(
        execution_agents_route, "AsyncSessionFactory", lambda: nullcontext(db)
    )
    hello = HelloMessage.model_validate(
        {
            "type": "hello",
            "protocolVersion": 1,
            "agentId": agent_id,
            "agentVersion": "1.0.0",
            "computerName": "desktop",
            "platform": "linux",
            "operations": [],
            "homeDirectory": "/home/user",
        }
    )

    accepted = await _register_snapshot(agent_id, hash_token("stale access key"), hello)

    assert accepted is None
    statement = db.scalar.await_args.args[0]
    assert "execution_agents.token_hash" in str(statement)


@pytest.fixture
def backend_build(monkeypatch):
    revision = "a" * 40
    monkeypatch.setattr(maintenance, "build_revision", lambda: revision)
    monkeypatch.setattr(maintenance, "__version__", "2026-10-08-aaaaaaaa")
    monkeypatch.setattr(execution_agents_route, "__version__", "2026-10-08-aaaaaaaa")
    return revision


async def test_public_installation_target_matches_the_running_build(backend_build) -> None:
    response = Response()
    target = await execution_agents_route.get_installation_target(response)
    assert (target.model_dump(), response.headers["Cache-Control"]) == (
        {"revision": backend_build, "version": "2026-10-08-aaaaaaaa"}, "no-store"
    )


async def test_component_targets_preserve_legacy_pair_and_reject_wrong_build(monkeypatch, backend_build):
    manifest = {
        key: {"revision": letter * 40, "version": f"2026-10-07-{letter * 8}"}
        for key, letter in zip(("agent", "desktop", "web", "legacy"), "bcde", strict=True)
    }
    manifest["backend"] = backend_build
    monkeypatch.setattr(maintenance, "component_manifest", lambda: manifest)
    assert maintenance.installation_target().model_dump() == manifest["agent"]
    assert (await execution_agents_route.get_installation_target(Response())).model_dump() == manifest["legacy"]
    for key in ("agent", "desktop", "web"):
        assert (await execution_agents_route.get_installation_target(Response(), key)).model_dump() == manifest[key]
    manifest["backend"] = "b" * 40
    with pytest.raises(ApiError, match="maintenance.targetUnavailable"):
        maintenance.installation_target()


@pytest.mark.parametrize("version, available", [
    ("2026-10-08-aaaaaaaa", True),
    ("2026-10-08-aaaaaaaa-dirty", False),
    ("unknown", False),
])
async def test_computer_list_includes_backend_reference_without_requiring_a_target(
    monkeypatch, backend_build, version, available,
) -> None:
    monkeypatch.setattr(execution_agents_route, "__version__", version)
    monkeypatch.setattr(maintenance, "__version__", version)
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = Mock(all=Mock(return_value=[]))
    result = await execution_agents_route.list_execution_agents(_user(), db)
    assert (result["backendVersion"], result["installationTarget"]) == (
        version, {"revision": backend_build, "version": version} if available else None,
    )


async def test_only_enabled_computers_are_visible_or_selectable(general_settings, preferences, personal_computers_disabled) -> None:
    general_settings.integrated_computer_enabled = True
    user = personal_computers_disabled
    hidden = _agent(user_id=user.id)
    visible = _agent(user_id=user.id, integrated=True)
    preferences.default_execution_agent_id = hidden.id
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = Mock(all=Mock(return_value=[visible]))
    db.execute.return_value = []
    result = await execution_agents_route.list_execution_agents(user, db)
    await execution_agents_route.list_execution_agent_statuses(user, db)
    for query in (db.scalars, db.execute):
        assert str(ExecutionAgent.integrated.is_(True)) in str(query.await_args.args[0].whereclause)
    assert result["personalComputersAllowed"] is False
    assert result["items"][0]["integrated"] is True
    assert result["defaultExecutionAgentId"] is None
    db.scalar.return_value = hidden
    with pytest.raises(ApiError, match="executionAgent.disabled"):
        await execution_agents_route.get_execution_agent(hidden.id, user, db)
    with pytest.raises(ApiError, match="executionAgent.disabled"):
        await set_default_execution_agent(DefaultExecutionAgentRequest(defaultExecutionAgentId=hidden.id), user, db)


async def test_wake_requires_owned_enabled_integrated_computer(monkeypatch, general_settings):
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    agent = _agent(user_id=user.id, integrated=True)
    db.scalar.return_value = agent
    wake = AsyncMock(return_value=True)
    monkeypatch.setattr(execution_agents_route, "ensure_awake", wake)
    with pytest.raises(ApiError, match="executionAgent.disabled"):
        await execution_agents_route.wake_execution_agent(agent.id, user, db)
    general_settings.integrated_computer_enabled = True
    db.scalar.return_value = None
    with pytest.raises(ApiError, match="executionAgent.notFound"):
        await execution_agents_route.wake_execution_agent(agent.id, user, db)
    assert user.id in db.scalar.await_args.args[0].compile().params.values()
    db.scalar.return_value = _agent(user_id=user.id)
    with pytest.raises(ApiError, match="executionAgent.unavailable"):
        await execution_agents_route.wake_execution_agent(db.scalar.return_value.id, user, db)
    wake.assert_not_awaited()
    db.scalar.return_value = agent
    await execution_agents_route.wake_execution_agent(agent.id, user, db)
    wake.assert_awaited_once_with(db, agent)


@pytest.mark.parametrize("revision, version", [
    (None, "2026-10-08-aaaaaaaa"),
    ("a" * 40, "2026-10-08-aaaaaaaa-dirty"),
    ("a" * 40, "2026-10-08-bbbbbbbb"),
])
def test_installation_target_rejects_unreproducible_builds(monkeypatch, revision, version) -> None:
    monkeypatch.setattr(maintenance, "build_revision", lambda: revision)
    monkeypatch.setattr(maintenance, "__version__", version)
    with pytest.raises(ApiError, match="maintenance.targetUnavailable"):
        execution_agents_route.installation_target()


@pytest.mark.parametrize("operation", ["maintenance.start", "maintenance.update"])
async def test_maintenance_password_is_forwarded_once_and_never_persisted(maintenance_setup, operation, backend_build) -> None:
    agent, db, request = maintenance_setup
    user = _user()
    agent.user_id = user.id
    agent.operations = [operation]

    result = await start_execution_agent_maintenance(
        agent.id, MaintenanceRequest(action="update", sudoPassword="private"), user, db, Response()
    )

    assert result["maintenance"]["status"] == "running"
    assert request.await_args.args[1] == operation
    assert "private" not in str(agent.maintenance)
    assert request.await_args.args[2]["sudoPassword"] == "private"
    assert request.await_args.args[2]["revision"] == backend_build
    assert db.commit.await_count == 1


async def test_container_maintenance_rejects_uninstall(maintenance_setup) -> None:
    agent, db, _ = maintenance_setup
    user = _user()
    agent.user_id = user.id
    with pytest.raises(ApiError, match="maintenance.unavailable"):
        await start_execution_agent_maintenance(
            agent.id, MaintenanceRequest(action="uninstall"), user, db, Response()
        )


@pytest.mark.parametrize("rejection", ["process.sudoAuthRequired", "maintenance.busy"])
async def test_maintenance_auth_prompt_and_callback_owner_check(maintenance_setup, rejection) -> None:
    agent, db, request = maintenance_setup
    user = _user()
    agent.user_id = user.id
    agent.operations = ["maintenance.start"]
    agent.token_hash = hash_token("agent-key")
    request.return_value = Mock(ok=False, error=Mock(code=rejection))

    with pytest.raises(ApiError) as error:
        await start_execution_agent_maintenance(
            agent.id, MaintenanceRequest(action="uninstall"), user, db, Response()
        )
    assert error.value.code == rejection
    assert agent.maintenance is None

    agent.maintenance = {"jobId": str(uuid4()), "action": "uninstall", "status": "running", "startedAt": datetime.now(UTC).isoformat()}
    with pytest.raises(ApiError) as error:
        await complete_execution_agent_maintenance(
            agent.id, uuid4(), MaintenanceCompletion(status="succeeded"), db, "Bearer agent-key"
        )
    assert error.value.code == "maintenance.jobUnavailable"
    with pytest.raises(ApiError) as error:
        await complete_execution_agent_maintenance(
            agent.id, uuid4(), MaintenanceCompletion(status="succeeded"), db, "Bearer wrong"
        )
    assert error.value.status_code == 401

    await complete_execution_agent_maintenance(
        agent.id, execution_agents_route.UUID(agent.maintenance["jobId"]),
        MaintenanceCompletion(status="succeeded"), db, "Bearer agent-key"
    )
    assert agent.maintenance["status"] == "succeeded"


async def test_disconnected_maintenance_is_unknown_not_success(maintenance_setup) -> None:
    agent, db, request = maintenance_setup
    user = _user()
    agent.user_id = user.id
    agent.operations = ["maintenance.start"]
    request.side_effect = ExecutionAgentError("executionAgent.outcomeUnknown")

    with pytest.raises(ApiError) as error:
        await start_execution_agent_maintenance(
            agent.id, MaintenanceRequest(action="update"), user, db, Response()
        )

    assert error.value.code == "executionAgent.outcomeUnknown"
    assert agent.maintenance["status"] == "unknown"
    with pytest.raises(ApiError) as second:
        await start_execution_agent_maintenance(
            agent.id, MaintenanceRequest(action="update"), user, db, Response()
        )
    assert second.value.code == "maintenance.busy"


@pytest.fixture
def maintenance_setup(monkeypatch, backend_build):
    agent = _agent(token_hash="a" * 64, signing_required=True, operations=["maintenance.update"], agent_version="older")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    db.scalars.return_value = [agent.id]
    db.get.return_value = agent
    monkeypatch.setattr(maintenance, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(maintenance.execution_agent_connections, "is_connected", lambda _: True)
    request = AsyncMock(return_value=Mock(ok=True))
    monkeypatch.setattr(maintenance.execution_agent_connections, "request", request)
    return agent, db, request


async def test_reset_requires_exact_confirmation_current_revision_and_idle_owned_computer(monkeypatch, general_settings):
    general_settings.integrated_computer_enabled = True
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    reset = execution_agents_route.reset_integrated_computer
    with pytest.raises(ValidationError):
        execution_agents_route.ResetComputerRequest(confirmation="yes", revision=1)
    payload = execution_agents_route.ResetComputerRequest(confirmation="ZURÜCKSETZEN", revision=1)
    monkeypatch.setattr(execution_agents_route, "launcher_status", lambda: "online")
    for agent, code in (
        (None, "notFound"),
        (_agent(), "unavailable"),
        (_agent(integrated=True, revision=2), "resetConflict"),
        (_agent(integrated=True, pending_reset_revision=1), "resetConflict"),
        (_agent(integrated=True), "resetBusy"),
    ):
        db.scalar.side_effect = [agent, uuid4()]
        with pytest.raises(ApiError, match=f"executionAgent.{code}"):
            await reset(uuid4(), payload, user, db)
    db.execute.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("integrated, code", [(True, "executionAgent.managed"), (False, "executionAgent.disabled")])
async def test_non_manageable_computers_reject_user_actions_and_automatic_updates(
    maintenance_setup, general_settings, integrated, code,
):
    general_settings.integrated_computer_enabled = True
    general_settings.personal_computers_allowed = False
    general_settings.agent_auto_update_enabled = True
    agent, db, request = maintenance_setup
    user = _user()
    agent.user_id = user.id
    agent.integrated = integrated
    for action, kwargs in [
        (create_execution_agent_pairing_token, {"response": Response()}),
        (unpair_execution_agent, {}),
        (execution_agents_route.revoke_execution_agent, {}),
        (update_execution_agent, {"payload": ExecutionAgentUpdateRequest(sudoCredentialId=uuid4())}),
        (update_execution_agent, {"payload": ExecutionAgentUpdateRequest(alias="Changed", autoUpdateEnabled=None)}),
        (start_execution_agent_maintenance, {"payload": MaintenanceRequest(action="update"), "response": Response()}),
    ]:
        with pytest.raises(ApiError, match=code):
            await action(agent_id=agent.id, user=user, db=db, **kwargs)
    with pytest.raises(ApiError, match=code):
        await maintenance.start_maintenance(db, agent, "update")
    await maintenance.auto_update_agents(agent.id)
    await maintenance.auto_update_agents()
    request.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("default, override, expected", [
    (False, None, False), (True, None, True), (False, True, True), (True, False, False),
])
async def test_auto_update_respects_instance_default_and_override(monkeypatch, maintenance_setup, default, override, expected):
    agent, db, request = maintenance_setup
    agent.auto_update_enabled = override
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(agentAutoUpdateEnabled=default)))
    await maintenance.auto_update_agents(agent.id)
    assert request.await_count == int(expected)


@pytest.mark.parametrize("values, connected, global_change", [
    ({"agent_version": "2026-10-08-aaaaaaaa"}, True, False),
    ({}, False, False),
    ({"operations": []}, True, False),
    ({"revoked_at": datetime.now(UTC)}, True, False),
    ({"token_hash": None}, True, False),
    ({"maintenance": {"status": "running"}}, True, False),
    ({"maintenance": {"status": "unknown"}}, True, False),
    ({"auto_update_enabled": True}, True, True),
])
async def test_auto_update_skips_ineligible_agents(monkeypatch, maintenance_setup, values, connected, global_change):
    agent, db, request = maintenance_setup
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(agentAutoUpdateEnabled=True)))
    monkeypatch.setattr(maintenance.execution_agent_connections, "is_connected", lambda _: connected)
    for field, value in values.items():
        setattr(agent, field, value)
    if agent.maintenance:
        agent.maintenance = {**agent.maintenance, "startedAt": datetime.now(UTC).isoformat()}
    await maintenance.auto_update_agents(None if global_change else agent.id)
    request.assert_not_awaited()


@pytest.mark.parametrize("code", ["process.sudoAuthRequired", "process.sudoAuthFailed", "maintenance.busy"])
async def test_auto_update_records_auth_errors_but_defers_busy_agents(monkeypatch, maintenance_setup, code):
    agent, db, request = maintenance_setup
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(agentAutoUpdateEnabled=True)))
    request.return_value = Mock(ok=False, error=Mock(code=code))
    await maintenance.auto_update_agents(agent.id)
    assert (agent.maintenance or {}).get("errorCode") == (None if code == "maintenance.busy" else code)


async def test_auto_update_reconnect_only_retries_an_undelivered_job_once(monkeypatch, maintenance_setup):
    agent, _, request = maintenance_setup
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(agentAutoUpdateEnabled=True)))
    monkeypatch.setattr(maintenance, "schedule_auto_update_retry", Mock())
    request.side_effect = ExecutionAgentError("executionAgent.unavailable")
    await maintenance.auto_update_agents(agent.id)
    await maintenance.auto_update_agents(agent.id)
    attempts_before_retry = request.await_count

    agent.maintenance = {**agent.maintenance, "retryAt": datetime.now(UTC).isoformat()}
    await maintenance.auto_update_agents(agent.id)
    await maintenance.auto_update_agents(agent.id)

    assert (attempts_before_retry, request.await_count) == (1, 2)


async def test_failed_manual_update_does_not_trigger_auto_update_on_reconnect(monkeypatch, maintenance_setup):
    agent, db, request = maintenance_setup
    agent.token_hash = hash_token("agent-key")
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(agentAutoUpdateEnabled=True)))
    await maintenance.start_maintenance(db, agent, "update", sudo_password=None)
    await complete_execution_agent_maintenance(
        agent.id, execution_agents_route.UUID(agent.maintenance["jobId"]),
        MaintenanceCompletion(status="failed"), db, "Bearer agent-key"
    )

    await maintenance.auto_update_agents(agent.id)

    request.assert_awaited_once()


@pytest.mark.parametrize("override", [True, False, None])
async def test_update_override_triggers_a_check_only_when_changed(monkeypatch, maintenance_setup, override):
    agent, db, _ = maintenance_setup
    agent.auto_update_enabled = not override if override is not None else True
    schedule = Mock()
    monkeypatch.setattr(execution_agents_route, "schedule_auto_updates", schedule)
    await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(autoUpdateEnabled=override), _user(), db)
    await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(autoUpdateEnabled=override, alias="Changed"), _user(), db)
    assert agent.auto_update_enabled is override
    schedule.assert_called_once_with(agent.id)


@pytest.mark.parametrize("platform, operation, uses_password", [
    ("linux", "maintenance.start", True), ("win32", "maintenance.start", False),
    ("linux", "maintenance.update", False),
])
async def test_assigned_secret_is_used_for_updates_and_can_be_unlinked(monkeypatch, maintenance_setup, platform, operation, uses_password):
    agent, db, request = maintenance_setup
    monkeypatch.setattr(execution_agents_route, "schedule_auto_updates", Mock())
    agent.platform = platform
    agent.operations = [operation]
    credential = Mock(id=uuid4(), metadata_json={"secret": True})
    monkeypatch.setattr(execution_agents_route, "get_personal_variable", AsyncMock(return_value=credential))
    monkeypatch.setattr(maintenance, "get_personal_variable", AsyncMock(return_value=credential))
    monkeypatch.setattr(maintenance, "personal_variable_value", lambda _: "private password")
    payload = await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(sudoCredentialId=credential.id), _user(), db)
    assert payload["sudoCredentialId"] == str(credential.id) and "private password" not in str(payload)
    await maintenance.start_maintenance(db, agent, "update")
    assert request.await_args.args[2].get("sudoPassword") == ("private password" if uses_password else None)
    assert "private password" not in str(agent.maintenance)
    await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(alias="Keep password"), _user(), db)
    assert agent.sudo_credential_id == credential.id
    if uses_password:
        agent.maintenance = None
        await maintenance.start_maintenance(db, agent, "update", sudo_password="one-time override")
        assert request.await_args.args[2]["sudoPassword"] == "one-time override"
    await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(sudoCredentialId=None), _user(), db)
    db.delete.assert_not_awaited()
    assert agent.sudo_credential_id is None


@pytest.mark.parametrize("password", ["", "first\nsecond", "first\rsecond", "first\x00second", "x" * 4097])
def test_one_time_sudo_password_rejects_invalid_values(password):
    with pytest.raises(ValidationError):
        MaintenanceRequest(action="update", sudoPassword=password)


@pytest.mark.parametrize("action", [execution_agents_route.unpair_execution_agent, execution_agents_route.revoke_execution_agent])
async def test_removing_pairing_unlinks_but_keeps_the_personal_secret(monkeypatch, maintenance_setup, action):
    agent, db, _ = maintenance_setup
    agent.sudo_credential_id = uuid4()
    monkeypatch.setattr(lifecycle, "commit_and_revoke_live_capabilities", AsyncMock())
    await action(agent.id, _user(), db)
    db.delete.assert_not_awaited()
    assert agent.sudo_credential_id is None


async def test_connection_schedules_update_after_registration(monkeypatch):
    agent_id = uuid4()
    owner_id = uuid4()
    hello = HelloMessage(
        type="hello", protocolVersion=1,
        agentId=agent_id, agentVersion="older", computerName="host", platform="linux",
        operations=["maintenance.update"], homeDirectory="/home/user",
    )
    websocket = AsyncMock(spec=WebSocket)
    websocket.headers = {"authorization": "Bearer access-key"}
    websocket.receive_text.side_effect = [hello.model_dump_json(by_alias=True), WebSocketDisconnect()]
    monkeypatch.setattr(execution_agents_route, "_authenticate", AsyncMock(return_value=(agent_id, "hash")))
    monkeypatch.setattr(execution_agents_route, "_register_snapshot", AsyncMock(return_value=owner_id))
    register = AsyncMock()
    monkeypatch.setattr(execution_agents_route.execution_agent_connections, "register", register)
    monkeypatch.setattr(execution_agents_route.execution_agent_connections, "unregister", AsyncMock())
    schedule = Mock(side_effect=lambda _: register.assert_awaited_once())
    monkeypatch.setattr(execution_agents_route, "schedule_auto_updates", schedule)
    await execution_agents_route.connect_execution_agent(websocket)
    register.assert_awaited_once_with(hello, websocket, owner_id=owner_id)
    schedule.assert_called_once_with(agent_id)


@pytest.mark.parametrize("variable", [None, Mock(metadata_json={"secret": False})])
async def test_assignment_rejects_unowned_or_nonsecret_variables(maintenance_setup, variable):
    agent, db, _ = maintenance_setup
    db.scalar.side_effect = [agent, variable]
    with pytest.raises(ApiError, match="personalVariable.notFound"):
        await update_execution_agent(agent.id, ExecutionAgentUpdateRequest(sudoCredentialId=uuid4()), _user(), db)
    assert agent.sudo_credential_id is None


async def test_update_never_uses_another_owners_credential(maintenance_setup):
    agent, db, request = maintenance_setup
    agent.sudo_credential_id = uuid4()
    agent.platform = "linux"
    agent.operations = ["maintenance.start"]
    db.scalar.return_value = None
    with pytest.raises(ApiError, match="personalVariable.notFound"):
        await maintenance.start_maintenance(db, agent, "update")
    request.assert_not_awaited()
    assert agent.user_id in db.scalar.await_args.args[0].compile().params.values()


@pytest.mark.parametrize("automatic, expected", [(False, "maintenance.update.interrupt"), (True, "maintenance.update")])
async def test_only_manual_updates_interrupt_work(maintenance_setup, automatic, expected):
    agent, db, request = maintenance_setup
    agent.operations.append("maintenance.update.interrupt")
    await maintenance.start_maintenance(db, agent, "update", automatic=automatic)
    assert request.await_args.args[1] == expected

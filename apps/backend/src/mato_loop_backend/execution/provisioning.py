"""Provision personal computers through the bundled launcher's private volume."""

import asyncio
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import false, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.sessions import hash_token
from mato_loop_backend.change_events import change_events
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.models import AgentRun, ExecutionAgent, UserAccount
from mato_loop_backend.settings import GeneralSettings, SettingsStore

CONTROL = Path("/provisioning")
_lock = asyncio.Lock()
_waking: dict[UUID, asyncio.Event] = {}
_pinned: set[UUID] = set()
PowerState = Literal["sleeping", "starting", "connected", "offline"]


def launcher_status() -> Literal["missing", "offline", "online"]:
    try:
        age = time.time() - (CONTROL / "heartbeat").stat().st_mtime
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "offline"
    return "online" if 0 <= age < 35 else "offline"


def power_state(agent_id: UUID) -> PowerState:
    if execution_agent_connections.is_connected(agent_id):
        return "connected"
    if launcher_status() != "online":
        return "offline"
    return "starting" if agent_id in _waking or agent_id in _pinned else "sleeping"


def wake_registered(agent_id: UUID) -> None:
    if event := _waking.get(agent_id):
        event.set()


async def ensure_awake(db: AsyncSession, agent: ExecutionAgent) -> bool:
    """Wake an authorized integrated computer. Callers still need a live snapshot."""
    agent_id, owner = agent.id, agent.user_id
    if agent.revoked_at is not None:
        return False
    if not agent.integrated or execution_agent_connections.snapshot(agent_id) is not None:
        return True
    if launcher_status() != "online":
        return False
    # One manifest request per cold start, even for concurrent file and terminal opens.
    event = _waking.get(agent_id)
    first = event is None
    if first:
        event = _waking[agent_id] = asyncio.Event()
        change_events.publish(owner, {("execution_agent_status", None)})
    try:
        async with asyncio.timeout(20):
            if first:
                await reconcile()
            if execution_agent_connections.snapshot(agent_id) is None:
                await event.wait()
    except (TimeoutError, OSError):
        return False
    finally:
        if first:
            _waking.pop(agent_id, None)
            event.set()
            change_events.publish(owner, {("execution_agents", None)})
    if execution_agent_connections.snapshot(agent_id) is None:
        return False
    # The initial handshake sets the home, permissions revision and capabilities.
    current = await owned_computer(db, owner, agent_id)
    return bool(current and current.integrated)


async def owned_computer(
    db: AsyncSession, owner_id: UUID, agent_id: UUID, *, lock: Literal["share", "update"] | None = None,
) -> ExecutionAgent | None:
    """Load a current, enabled computer without starting it or granting access."""
    statement = select(ExecutionAgent).where(
        ExecutionAgent.id == agent_id, ExecutionAgent.user_id == owner_id, ExecutionAgent.revoked_at.is_(None),
    ).execution_options(populate_existing=True)
    if lock:
        statement = statement.with_for_update(read=lock == "share")
    agent = await db.scalar(statement)
    if agent is None or not enabled(agent, await SettingsStore.load(db, GeneralSettings)):
        return None
    return agent


def enabled(agent: ExecutionAgent, settings: GeneralSettings) -> bool:
    return settings.integrated_computer_enabled if agent.integrated else settings.personal_computers_allowed


def allowed_agents(settings: GeneralSettings):
    if settings.personal_computers_allowed == settings.integrated_computer_enabled:
        return true() if settings.personal_computers_allowed else false()
    return ExecutionAgent.integrated.is_(settings.integrated_computer_enabled)


def issue_pairing_token(agent: ExecutionAgent, duration_seconds: int) -> str:
    token = secrets.token_urlsafe(48)
    agent.registration_token_hash = hash_token(token)
    agent.registration_expires_at = datetime.now(UTC) + timedelta(seconds=duration_seconds)
    return token


async def _manifest(db: AsyncSession, previous: list[dict]) -> list[dict]:
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    if not settings.integrated_computer_enabled:
        return []
    owners = await db.scalars(select(UserAccount.id).where(UserAccount.is_active).order_by(UserAccount.created_at, UserAccount.id))
    # Pairing and assignment changes serialize on the same settings lock. Do not
    # take a write lock on every user's computer while another request wakes it.
    agents = await db.scalars(select(ExecutionAgent).where(ExecutionAgent.integrated))
    by_owner = {agent.user_id: agent for agent in agents}
    active = set(await db.scalars(select(AgentRun.execution_agent_id).where(
        AgentRun.execution_agent_id.is_not(None),
        AgentRun.status.in_(("queued", "running", "waiting_approval", "waiting_input")),
    ).distinct()))
    tokens = {entry["agentId"]: entry.get("pairingToken") for entry in previous}
    desired = []
    for owner in owners:
        agent = by_owner.get(owner)
        if agent is None:
            agent = ExecutionAgent(id=uuid4(), user_id=owner, alias="MatoLoop", integrated=True)
            db.add(agent)
        if agent.revoked_at is not None:
            continue
        idle = 0 if agent.id in active else settings.integrated_computer_idle_minutes * 60
        entry = {"userId": str(owner), "agentId": str(agent.id), "idleSeconds": idle, "wake": agent.id in _waking}
        if agent.token_hash is None and (not idle or entry["wake"]):
            token = tokens.get(str(agent.id))
            if not (
                token and hash_token(token) == agent.registration_token_hash
                and agent.registration_expires_at and agent.registration_expires_at > datetime.now(UTC)
            ):
                token = issue_pairing_token(agent, 300)
            entry["pairingToken"] = token
        elif agent.registration_token_hash is not None:
            agent.registration_token_hash = agent.registration_expires_at = None
        desired.append(entry)
    return desired


async def reconcile() -> None:
    if not CONTROL.is_dir():
        return
    async with _lock:
        requested = _waking.copy()
        # Only the backend and privileged launcher may traverse this mount.
        CONTROL.chmod(0o700)
        path = CONTROL / "agents.json"
        previous = json.loads(path.read_bytes()) if path.exists() else None
        async with AsyncSessionFactory() as db, db.begin():
            desired = await _manifest(db, previous or [])
        # Publish only committed registrations. Retry lost/expired tokens on the next pass.
        if desired != previous:
            with NamedTemporaryFile(dir=CONTROL, delete_on_close=False) as pending:
                pending.write(json.dumps(desired).encode())
                pending.close()
                Path(pending.name).replace(path)
        _pinned.clear()
        _pinned.update(UUID(entry["agentId"]) for entry in desired if not entry["idleSeconds"])
        # A concurrent deactivation or account removal wins over a wake request.
        if requested:
            assigned = {UUID(entry["agentId"]) for entry in desired}
            for agent_id, event in requested.items():
                if agent_id not in assigned:
                    event.set()

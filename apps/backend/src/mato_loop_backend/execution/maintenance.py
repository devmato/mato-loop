from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import __version__
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.build_info import build_revision, component_manifest, is_clean_build
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.execution import ExecutionAgentError, execution_agent_connections
from mato_loop_backend.execution.provisioning import enabled
from mato_loop_backend.models import ExecutionAgent
from mato_loop_backend.personal_variables import (
    PersonalVariableError,
    get_personal_variable,
    personal_variable_value,
)
from mato_loop_backend.settings import GeneralSettings, SettingsStore

logger = logging.getLogger(__name__)
MAINTENANCE_LIMIT = timedelta(minutes=65)
AUTO_UPDATE_RETRY_DELAY = timedelta(minutes=2)
_auto_update_tasks: set[asyncio.Task] = set()
_auto_update_retries: dict[UUID, asyncio.Task] = {}


Component = Literal["agent", "desktop", "web", "legacy"]


class InstallationTarget(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    version: str


def installation_target(component: Component = "agent") -> InstallationTarget:
    revision = build_revision()
    unavailable = ApiError(409, "maintenance.targetUnavailable", headers={"Cache-Control": "no-store"})
    if not revision or not is_clean_build(revision, __version__):
        raise unavailable
    try:
        manifest = component_manifest()
        if not manifest:
            return InstallationTarget(revision=revision, version=__version__)
        target = InstallationTarget.model_validate(manifest.get(component))
        if manifest.get("backend") == revision and is_clean_build(target.revision, target.version):
            return target
    except (OSError, ValueError):
        logger.error("Invalid component metadata for %s", component)
    raise unavailable


def maintenance_state(agent: ExecutionAgent) -> dict | None:
    state = agent.maintenance
    if state and state["status"] == "running":
        started = datetime.fromisoformat(state["startedAt"])
        if datetime.now(UTC) - started > MAINTENANCE_LIMIT:
            return {**state, "status": "unknown"}
    return state


async def start_maintenance(
    db: AsyncSession, agent: ExecutionAgent, action: Literal["update", "uninstall"],
    *, sudo_password: str | None = None, target: InstallationTarget | None = None,
    automatic: bool = False,
) -> dict:
    # Callers hold the agent row lock until the running job has been committed.
    agent_id = agent.id
    if agent.revoked_at is not None:
        raise ApiError(409, "executionAgent.revoked")
    if not enabled(agent, await SettingsStore.load(db, GeneralSettings)):
        raise ApiError(403, "executionAgent.disabled")
    if agent.integrated:
        raise ApiError(403, "executionAgent.managed")
    if not agent.signing_required and action != "update":
        raise ApiError(409, "maintenance.unavailable")
    if (
        agent.maintenance
        and agent.maintenance["status"] in {"running", "unknown"}
        and datetime.now(UTC) - datetime.fromisoformat(agent.maintenance["startedAt"])
        <= MAINTENANCE_LIMIT
    ):
        raise ApiError(409, "maintenance.busy")
    if not execution_agent_connections.is_connected(agent_id):
        raise ApiError(503, "executionAgent.unavailable")
    generation = execution_agent_connections.generation(agent_id)
    operation = (
        "maintenance.update"
        if action == "update" and "maintenance.update" in agent.operations
        else "maintenance.start"
    )
    if operation not in agent.operations:
        raise ApiError(409, "maintenance.unavailable")
    if action == "update" and not automatic and "maintenance.update.interrupt" in agent.operations:
        operation = "maintenance.update.interrupt"
    revision = (target or installation_target()).revision if action == "update" else None
    previous = agent.maintenance
    last_auto_update = (previous or {}).get("autoUpdate")
    attempt = 0
    if automatic:
        attempt = (
            last_auto_update["attempt"] + 1
            if last_auto_update and last_auto_update["revision"] == revision else 1
        )
        last_auto_update = {"revision": revision, "attempt": attempt}
    elif revision and (not last_auto_update or last_auto_update["revision"] != revision):
        # A manual install must not be followed by an automatic install on reconnect.
        last_auto_update = {"revision": revision, "attempt": 0}
    job_id = str(uuid4())
    agent.maintenance = {
        "jobId": job_id,
        "action": action,
        "status": "running",
        "startedAt": datetime.now(UTC).isoformat(),
        **({"automatic": True} if automatic else {}),
        **({"autoUpdate": last_auto_update} if last_auto_update else {}),
    }
    await db.commit()
    try:
        credential_id = (
            agent.sudo_credential_id
            if action == "update" and agent.platform == "linux"
            and "maintenance.update" not in agent.operations and sudo_password is None
            else None
        )
        # Admission locks were released. Recheck without holding a connection across dispatch.
        async with db.begin():
            if credential_id:
                credential = await get_personal_variable(db, agent.user_id, credential_id)
            if not enabled(agent, await SettingsStore.load(db, GeneralSettings)):
                raise ApiError(403, "executionAgent.disabled")
        if credential_id:
            if credential is None or credential.metadata_json.get("secret") is not True:
                raise ApiError(409, "personalVariable.notFound")
            try:
                sudo_password = personal_variable_value(credential)
            except PersonalVariableError as exc:
                raise ApiError(409, exc.code) from exc
            if not 1 <= len(sudo_password) <= 4096 or any(c in sudo_password for c in "\r\n\x00"):
                raise ApiError(409, "personalVariable.valueInvalid")
        result = await execution_agent_connections.request(
            agent_id, operation,
            {
                "action": action, "jobId": job_id,
                **({"revision": revision} if revision else {}),
                **({"sudoPassword": sudo_password} if sudo_password else {}),
            },
            timeout=120 if operation == "maintenance.update.interrupt" else 35, expected_generation=generation,
        )
        if not result.ok:
            code = result.error.code if result.error else "maintenance.failed"
            if code not in {
                "process.sudoAuthRequired", "process.sudoAuthFailed", "maintenance.unavailable",
                "maintenance.busy",
            }:
                code = "maintenance.failed"
            raise ApiError(409 if code != "maintenance.failed" else 502, code)
    except (ExecutionAgentError, ApiError) as exc:
        code = exc.code
        # After dispatch, a lost connection is reported as outcomeUnknown, not unavailable or replaced.
        not_dispatched = automatic and isinstance(exc, ExecutionAgentError) and code in {
            "executionAgent.unavailable", "executionAgent.replaced",
        }
        unknown = not not_dispatched and code in {
            "executionAgent.outcomeUnknown", "executionAgent.timeout", "executionAgent.replaced"
        }
        retry = (
            datetime.now(UTC) + AUTO_UPDATE_RETRY_DELAY
            if attempt == 1 and not_dispatched else None
        )
        current = await db.get(ExecutionAgent, agent_id, with_for_update=True, populate_existing=True)
        if current and current.maintenance and current.maintenance["jobId"] == job_id:
            if code in {"maintenance.busy", "executionAgent.disabled"} or (
                not automatic and code in {"process.sudoAuthRequired", "process.sudoAuthFailed"}
            ):
                current.maintenance = previous
            elif current.maintenance["status"] == "running":
                current.maintenance = {
                    **current.maintenance,
                    "status": "unknown" if unknown else "failed",
                    "errorCode": "maintenance.failed" if code.startswith("executionAgent.") else code,
                    **({"retryAt": retry.isoformat()} if retry else {}),
                }
            else:
                retry = None
            await db.commit()
            if retry:
                schedule_auto_update_retry(agent_id, retry)
        if isinstance(exc, ApiError):
            raise
        raise ApiError(
            503, code if unknown or code == "executionAgent.unavailable" else "maintenance.failed",
        ) from exc
    await db.refresh(agent)
    return {"maintenance": maintenance_state(agent)}


async def auto_update_agents(agent_id: UUID | None = None) -> None:
    try:
        target = installation_target()
        async with AsyncSessionFactory() as db:
            statement = select(ExecutionAgent.id).where(
                ExecutionAgent.revoked_at.is_(None), ExecutionAgent.integrated.is_(False),
            )
            statement = statement.where(
                ExecutionAgent.id == agent_id if agent_id else ExecutionAgent.auto_update_enabled.is_(None)
            )
            agent_ids = list(await db.scalars(statement))
        for identifier in agent_ids:
            if not execution_agent_connections.is_connected(identifier):
                continue
            try:
                async with AsyncSessionFactory() as db:
                    agent = await db.get(ExecutionAgent, identifier, with_for_update=True)
                    if agent is None or agent.revoked_at is not None or agent.token_hash is None:
                        continue
                    settings = await SettingsStore.load(db, GeneralSettings)
                    auto_update = (
                        agent.auto_update_enabled if agent.auto_update_enabled is not None
                        else settings.agent_auto_update_enabled
                    )
                    if (
                        agent.integrated or not enabled(agent, settings)
                        or not auto_update or agent.agent_version == target.version
                        or not {"maintenance.start", "maintenance.update"}.intersection(agent.operations)
                        or (agent_id is None and agent.auto_update_enabled is not None)
                    ):
                        continue
                    state = agent.maintenance or {}
                    attempted = state.get("autoUpdate")
                    if attempted and attempted["revision"] == target.revision:
                        if not state.get("retryAt") or attempted["attempt"] >= 2:
                            continue
                        retry_at = datetime.fromisoformat(state["retryAt"])
                        if retry_at > datetime.now(UTC):
                            schedule_auto_update_retry(identifier, retry_at)
                            continue
                    await start_maintenance(db, agent, "update", target=target, automatic=True)
            except ApiError as exc:
                logger.info("Automatic Agent update for %s was not started: %s", identifier, exc.code)
    except ApiError as exc:
        logger.info("Automatic Agent updates unavailable: %s", exc.code)
    except Exception:
        # Never log exception details from credential handling.
        logger.error("Automatic Agent update check failed")


def schedule_auto_updates(agent_id: UUID | None = None) -> None:
    task = asyncio.create_task(auto_update_agents(agent_id))
    _auto_update_tasks.add(task)
    task.add_done_callback(_auto_update_tasks.discard)


def schedule_auto_update_retry(agent_id: UUID, retry_at: datetime) -> None:
    if agent_id in _auto_update_retries:
        return

    async def retry() -> None:
        try:
            await asyncio.sleep(max(0, (retry_at - datetime.now(UTC)).total_seconds()))
        finally:
            _auto_update_retries.pop(agent_id, None)
        await auto_update_agents(agent_id)

    task = asyncio.create_task(retry())
    _auto_update_retries[agent_id] = task
    _auto_update_tasks.add(task)
    task.add_done_callback(_auto_update_tasks.discard)


async def stop_auto_updates() -> None:
    tasks = list(_auto_update_tasks)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    _auto_update_retries.clear()

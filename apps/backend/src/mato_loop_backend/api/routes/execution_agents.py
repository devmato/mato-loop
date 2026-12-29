from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import __version__
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.config import PROJECT_ROOT
from mato_loop_backend.db.session import AsyncSessionFactory, get_db_session
from mato_loop_backend.execution import (
    ExecutionAgentError,
    HelloMessage,
    execution_agent_connections,
    lifecycle,
)
from mato_loop_backend.execution.maintenance import (
    Component,
    InstallationTarget,
    installation_target,
    maintenance_state,
    schedule_auto_updates,
    start_maintenance,
)
from mato_loop_backend.execution.protocol import MAX_MESSAGE_BYTES, PROTOCOL_VERSION
from mato_loop_backend.execution.provisioning import (
    PowerState,
    allowed_agents,
    enabled,
    ensure_awake,
    issue_pairing_token,
    launcher_status,
    power_state,
    request_reset,
    wake_registered,
)
from mato_loop_backend.execution.signing import signing_key
from mato_loop_backend.models import ExecutionAgent, UserAccount
from mato_loop_backend.personal_variables import get_personal_variable
from mato_loop_backend.public_url import resolve_public_base_url
from mato_loop_backend.security import hash_token, require_user
from mato_loop_backend.settings import GeneralSettings, SettingsStore, UserPreferences

router = APIRouter(prefix="/execution-agents")
installer_router = APIRouter(include_in_schema=False)
PAIRING_DURATION_DEFAULT_SECONDS = 1800
PAIRING_DURATION_MAXIMUM_SECONDS = 86400


async def _installer_origin(request: Request, db: Annotated[AsyncSession, Depends(get_db_session)]) -> str:
    settings = await SettingsStore.load(db, GeneralSettings)
    try:
        origin, _ = resolve_public_base_url(settings.public_base_url, request)
    except ValueError as exc:
        raise ApiError(422, "settings.publicUrlInvalid") from exc
    # The origin becomes executable script text. Accept only literal host/port characters.
    if not re.fullmatch(r"https?://[a-zA-Z0-9._:\[\]-]+", origin):
        raise ApiError(422, "settings.publicUrlInvalid")
    return origin


@installer_router.get("/install.sh")
async def shell_setup(origin: Annotated[str, Depends(_installer_origin)]) -> Response:
    # The shell must parse the complete group before running any part of the pipe.
    return Response(
        f"""#!/bin/sh
(
    set -eu
    url='{origin}'
    file=$(mktemp)
    trap 'rm -f "$file"' EXIT
    curl -q -fsS "$url/api/execution-agents/install.sh" -o "$file"
    sh "$file" --setup --instance-url "$url" </dev/tty
)
""",
        media_type="text/x-shellscript",
        headers={"Cache-Control": "no-store"},
    )


@installer_router.get("/install.ps1")
async def powershell_setup(origin: Annotated[str, Depends(_installer_origin)]) -> Response:
    return Response(
        f"""& {{
    $url = '{origin}'
    $file = Join-Path $env:TEMP ([guid]::NewGuid().ToString() + '.ps1')
    try {{
        Invoke-WebRequest -UseBasicParsing -ErrorAction Stop -Uri "$url/api/execution-agents/setup.ps1" -OutFile $file
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File $file -InstanceUrl $url
        if ($LASTEXITCODE -ne 0) {{ throw "MatoLoop setup failed ($LASTEXITCODE)." }}
    }} finally {{
        Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
    }}
}}
""",
        media_type="text/plain",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/install.sh", include_in_schema=False)
async def download_installer() -> FileResponse:
    return FileResponse(
        PROJECT_ROOT / "scripts/install-matoloop-agent.sh",
        media_type="text/x-shellscript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/install.ps1", include_in_schema=False)
async def download_windows_installer() -> FileResponse:
    return FileResponse(
        PROJECT_ROOT / "scripts/install-matoloop-agent.ps1",
        media_type="text/plain",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/setup.ps1", include_in_schema=False)
async def download_windows_setup() -> FileResponse:
    return FileResponse(
        PROJECT_ROOT / "scripts/install.ps1",
        media_type="text/plain",
        headers={"Cache-Control": "no-cache"},
    )


def _camel(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(part.capitalize() for part in rest)


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel,
        populate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
    )


class ExecutionAgentStatus(ApiModel):
    id: UUID
    connected: bool
    power_state: PowerState | None = None
    update_required: bool
    last_seen_at: datetime | None
    operations: list[str]
    revision: int


class ExecutionAgentStatuses(ApiModel):
    items: list[ExecutionAgentStatus]


@router.get("/installation-target")
async def get_installation_target(response: Response, component: Component = "legacy") -> InstallationTarget:
    # Old installers use one SHA for both downloads; give them a complete bridge release.
    response.headers["Cache-Control"] = "no-store"
    return installation_target(component)


class ExecutionAgentAliasRequest(ApiModel):
    alias: str = Field(default="", max_length=160)

    @field_validator("alias")
    @classmethod
    def normalize_alias(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


ExecutionPolicy = Literal["auto", "ask", "deny"]


class PairingTokenRequest(ApiModel):
    pairing_token_duration_seconds: int = Field(
        default=PAIRING_DURATION_DEFAULT_SECONDS,
        ge=PAIRING_DURATION_DEFAULT_SECONDS,
        le=PAIRING_DURATION_MAXIMUM_SECONDS,
    )


class ExecutionAgentRequest(ExecutionAgentAliasRequest, PairingTokenRequest):
    sudo_credential_id: UUID | None = None
    home_filesystem_policy: ExecutionPolicy = "auto"
    external_filesystem_policy: ExecutionPolicy = "ask"
    home_shell_enabled: bool = True
    external_shell_enabled: bool = True
    auto_update_enabled: StrictBool | None = None


class PairExecutionAgentRequest(ApiModel):
    protocol_version: Literal[2]
    agent_id: UUID
    access_key_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class DefaultExecutionAgentRequest(ApiModel):
    default_execution_agent_id: UUID | None = None


class ExecutionAgentUpdateRequest(ApiModel):
    sudo_credential_id: UUID | None = None
    alias: str | None = Field(default=None, max_length=160)
    home_filesystem_policy: ExecutionPolicy | None = None
    external_filesystem_policy: ExecutionPolicy | None = None
    home_shell_enabled: bool | None = None
    external_shell_enabled: bool | None = None
    auto_update_enabled: StrictBool | None = None

    _normalize_alias = field_validator("alias")(ExecutionAgentAliasRequest.normalize_alias.__func__)

    @model_validator(mode="after")
    def require_change(self) -> ExecutionAgentUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class MaintenanceRequest(ApiModel):
    action: Literal["update", "uninstall"]
    sudo_password: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)

    @field_validator("sudo_password")
    @classmethod
    def valid_password(cls, value: str | None) -> str | None:
        if value is not None and any(character in value for character in "\r\n\x00"):
            raise ValueError("invalid sudo password")
        return value


class MaintenanceCompletion(ApiModel):
    status: Literal["succeeded", "failed"]


class ResetComputerRequest(ApiModel):
    confirmation: Literal["ZURÜCKSETZEN"]
    revision: int = Field(strict=True, ge=1)


def _valid_registration(agent: ExecutionAgent, now: datetime) -> bool:
    return (
        agent.revoked_at is None
        and agent.token_hash is None
        and agent.registration_token_hash is not None
        and agent.registration_expires_at is not None
        and agent.registration_expires_at > now
    )


def _agent_payload(agent: ExecutionAgent) -> dict:
    now = datetime.now(UTC)
    pending = _valid_registration(agent, now)
    pairing_state = "pending" if pending else "paired" if agent.token_hash is not None else "unpaired"
    payload = {
        "id": str(agent.id),
        "integrated": agent.integrated,
        "alias": agent.alias,
        "displayName": agent.display_name,
        "computerName": agent.computer_name,
        "agentVersion": agent.agent_version,
        "platform": agent.platform,
        "revision": agent.revision,
        "operations": agent.operations,
        "maintenance": maintenance_state(agent),
        "autoUpdateEnabled": agent.auto_update_enabled,
        "sudoCredentialId": str(agent.sudo_credential_id) if agent.sudo_credential_id else None,
        "homeDirectory": agent.home_directory,
        "homeFilesystemPolicy": agent.home_filesystem_policy,
        "externalFilesystemPolicy": agent.external_filesystem_policy,
        "homeShellEnabled": agent.home_shell_enabled,
        "externalShellEnabled": agent.external_shell_enabled,
        "pairingState": pairing_state,
        "updateRequired": pairing_state == "paired" and not agent.signing_required,
        "connected": pairing_state == "paired"
        and agent.revoked_at is None
        and execution_agent_connections.is_connected(agent.id),
        "lastSeenAt": agent.last_connected_at,
        "revokedAt": agent.revoked_at,
        "createdAt": agent.created_at,
        "updatedAt": agent.updated_at,
    }
    if agent.integrated:
        payload["powerState"] = power_state(agent.id)
        payload["resetPending"] = agent.pending_reset_revision is not None
    if pending:
        payload["pairingTokenExpiresAt"] = agent.registration_expires_at
    return payload


def _pairing_envelope(agent: ExecutionAgent, token: str) -> dict:
    return {
        "agent": _agent_payload(agent),
        "pairingToken": token,
        "pairingTokenExpiresAt": agent.registration_expires_at,
        "websocketUrl": "/api/execution-agents/connect",
    }


def _http_bearer_token(authorization: str | None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "executionAgent.pairingTokenInvalid")
    return token


async def _owned_agent(
    db: AsyncSession, user_id: UUID, agent_id: UUID, *,
    access: Literal["read", "configure", "manage"] = "read",
) -> ExecutionAgent:
    settings = await SettingsStore.load(db, GeneralSettings, for_update=access != "read")
    statement = select(ExecutionAgent).where(
        ExecutionAgent.id == agent_id, ExecutionAgent.user_id == user_id
    )
    if access != "read":
        statement = statement.with_for_update()
    agent = await db.scalar(statement)
    if agent is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "executionAgent.notFound")
    if not enabled(agent, settings):
        raise ApiError(status.HTTP_403_FORBIDDEN, "executionAgent.disabled")
    if access == "manage" and agent.integrated:
        raise ApiError(status.HTTP_403_FORBIDDEN, "executionAgent.managed")
    return agent


async def _validate_sudo_credential(db: AsyncSession, owner_id: UUID, credential_id: UUID | None) -> None:
    if credential_id is not None:
        variable = await get_personal_variable(db, owner_id, credential_id)
        if variable is None or variable.metadata_json.get("secret") is not True:
            raise ApiError(422, "personalVariable.notFound", field="sudoCredentialId")


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_execution_agent(
    payload: ExecutionAgentRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    response: Response,
) -> dict:
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    if not settings.personal_computers_allowed:
        raise ApiError(status.HTTP_403_FORBIDDEN, "executionAgent.disabled")
    await _validate_sudo_credential(db, user.id, payload.sudo_credential_id)
    fields = payload.model_dump(by_alias=False, exclude={"pairing_token_duration_seconds"})
    agent = ExecutionAgent(user_id=user.id, integrated=False, **fields)
    token = issue_pairing_token(agent, payload.pairing_token_duration_seconds)
    db.add(agent)
    await db.flush()
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return _pairing_envelope(agent, token)


@router.get("/pairing-policy")
async def execution_agent_pairing_policy(
    _user: Annotated[UserAccount, Depends(require_user)],
) -> dict[str, int]:
    return {
        "defaultDurationSeconds": PAIRING_DURATION_DEFAULT_SECONDS,
        "maximumDurationSeconds": PAIRING_DURATION_MAXIMUM_SECONDS,
    }


def _paired_response() -> Response:
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={
        "X-MatoLoop-Signing-Key": signing_key().public_key().public_bytes_raw().hex(),
        "Cache-Control": "no-store",
    })


@router.post("/pair", status_code=status.HTTP_204_NO_CONTENT)
async def pair_execution_agent(
    payload: PairExecutionAgentRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    presented_hash = hash_token(_http_bearer_token(authorization))
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    agent = await db.scalar(
        select(ExecutionAgent)
        .where(ExecutionAgent.id == payload.agent_id)
        .with_for_update()
    )
    if agent is None or agent.revoked_at is not None or not enabled(agent, settings):
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "executionAgent.pairingTokenInvalid")
    if agent.token_hash == payload.access_key_hash:
        await db.commit()
        return _paired_response()
    migrated_legacy_token = False
    if agent.token_hash is not None:
        if agent.integrated or agent.token_is_legacy is not True or not secrets.compare_digest(
            agent.token_hash, presented_hash
        ):
            raise ApiError(status.HTTP_409_CONFLICT, "executionAgent.alreadyPaired")
        migrated_legacy_token = True
    else:
        if agent.registration_token_hash is None or not secrets.compare_digest(
            agent.registration_token_hash, presented_hash
        ):
            raise ApiError(status.HTTP_401_UNAUTHORIZED, "executionAgent.pairingTokenInvalid")
        if (
            agent.registration_expires_at is None
            or agent.registration_expires_at <= datetime.now(UTC)
        ):
            raise ApiError(status.HTTP_410_GONE, "executionAgent.pairingTokenExpired")
    response = _paired_response()
    agent.token_hash = payload.access_key_hash
    agent.signing_required = True
    agent.token_is_legacy = False
    agent.registration_token_hash = None
    agent.registration_expires_at = None
    agent.pending_reset_revision = None
    agent.revoked_at = None
    agent.revision += 1
    agent.updated_at = datetime.now(UTC)
    if migrated_legacy_token:
        await lifecycle.commit_and_revoke_live_capabilities(db, agent.id)
    else:
        await db.commit()
    return response


@router.get("/status")
async def list_execution_agent_statuses(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> ExecutionAgentStatuses:
    general = await SettingsStore.load(db, GeneralSettings)
    rows = await db.execute(
        select(
            ExecutionAgent.id, ExecutionAgent.last_connected_at, ExecutionAgent.operations,
            ExecutionAgent.revision, ExecutionAgent.signing_required, ExecutionAgent.integrated,
        ).where(
            ExecutionAgent.user_id == user.id,
            ExecutionAgent.revoked_at.is_(None),
            ExecutionAgent.token_hash.is_not(None) | ExecutionAgent.integrated,
            allowed_agents(general),
        )
    )
    return ExecutionAgentStatuses(items=[
        ExecutionAgentStatus(
            id=agent_id, connected=execution_agent_connections.is_connected(agent_id), last_seen_at=last_seen,
            operations=operations, revision=revision, update_required=not integrated and not signing_required,
            power_state=power_state(agent_id) if integrated else None,
        )
        for agent_id, last_seen, operations, revision, signing_required, integrated in rows
    ])


@router.get("")
async def list_execution_agents(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    general = await SettingsStore.load(db, GeneralSettings)
    agents = (await db.scalars(select(ExecutionAgent).where(
        ExecutionAgent.user_id == user.id, ExecutionAgent.revoked_at.is_(None), allowed_agents(general),
    ).order_by(ExecutionAgent.created_at, ExecutionAgent.id))).all()
    preferences = await SettingsStore.load(db, UserPreferences, user_id=user.id)
    try:
        target = installation_target().model_dump()
    except ApiError:
        target = None
    return {
        "items": [_agent_payload(agent) for agent in agents],
        "backendVersion": __version__,
        "installationTarget": target,
        "autoUpdateDefault": general.agent_auto_update_enabled,
        "personalComputersAllowed": general.personal_computers_allowed,
        "defaultExecutionAgentId": (
            str(preferences.default_execution_agent_id)
            if any(agent.id == preferences.default_execution_agent_id for agent in agents)
            else None
        ),
    }


@router.put("/default")
async def set_default_execution_agent(
    payload: DefaultExecutionAgentRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, str | None]:
    if payload.default_execution_agent_id is not None:
        agent = await _owned_agent(db, user.id, payload.default_execution_agent_id, access="configure")
        if agent.revoked_at is not None:
            raise ApiError(status.HTTP_409_CONFLICT, "executionAgent.revoked")
    preferences = await SettingsStore.load(
        db, UserPreferences, user_id=user.id, for_update=True
    )
    preferences.default_execution_agent_id = payload.default_execution_agent_id
    await SettingsStore.save(db, preferences, user_id=user.id)
    await db.commit()
    return {
        "defaultExecutionAgentId": (
            str(preferences.default_execution_agent_id)
            if preferences.default_execution_agent_id
            else None
        )
    }


@router.get("/{agent_id}")
async def get_execution_agent(
    agent_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    return _agent_payload(await _owned_agent(db, user.id, agent_id))


@router.post("/{agent_id}/wake")
async def wake_execution_agent(
    agent_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id)
    if not agent.integrated or agent.revoked_at is not None:
        raise ApiError(409, "executionAgent.unavailable")
    # Do not keep a pool connection checked out while waiting for the handshake.
    await db.commit()
    if not await ensure_awake(db, agent):
        raise ApiError(503, "executionAgent.unavailable")
    return _agent_payload(agent)


@router.post("/{agent_id}/reset", status_code=status.HTTP_202_ACCEPTED)
async def reset_integrated_computer(
    agent_id: UUID,
    payload: ResetComputerRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id, access="configure")
    if not agent.integrated or agent.revoked_at is not None:
        raise ApiError(409, "executionAgent.unavailable")
    if agent.pending_reset_revision is not None or payload.revision != agent.revision:
        raise ApiError(409, "executionAgent.resetConflict")
    if launcher_status() != "online":
        raise ApiError(503, "executionAgent.unavailable")
    if not await request_reset(db, agent):
        raise ApiError(409, "executionAgent.resetBusy")
    await lifecycle.commit_and_revoke_live_capabilities(db, agent.id)
    return _agent_payload(agent)


@router.post("/{agent_id}/maintenance")
async def start_execution_agent_maintenance(
    agent_id: UUID,
    payload: MaintenanceRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    response: Response,
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id, access="manage")
    response.headers["Cache-Control"] = "no-store"
    return await start_maintenance(db, agent, payload.action, sudo_password=payload.sudo_password)


@router.post("/{agent_id}/maintenance/{job_id}/complete", status_code=204)
async def complete_execution_agent_maintenance(
    agent_id: UUID,
    job_id: UUID,
    payload: MaintenanceCompletion,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    token_hash = hash_token(_http_bearer_token(authorization))
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    agent = await db.get(ExecutionAgent, agent_id, with_for_update=True)
    if (
        agent is None or agent.revoked_at is not None or not agent.token_hash
        or not secrets.compare_digest(agent.token_hash, token_hash)
    ):
        raise ApiError(401, "executionAgent.pairingTokenInvalid")
    if not enabled(agent, settings):
        raise ApiError(403, "executionAgent.disabled")
    if agent.integrated:
        raise ApiError(403, "executionAgent.managed")
    state = agent.maintenance
    if (
        not state or state["jobId"] != str(job_id)
        or state["status"] not in {"running", "unknown", payload.status}
    ):
        raise ApiError(409, "maintenance.jobUnavailable")
    if state["status"] in {"running", "unknown"}:
        agent.maintenance = {
            **{key: value for key, value in state.items() if key != "errorCode"},
            "status": payload.status,
            "finishedAt": datetime.now(UTC).isoformat(),
            **({"errorCode": "maintenance.failed"} if payload.status == "failed" else {}),
        }
    await db.commit()
    return Response(status_code=204)


@router.patch("/{agent_id}")
async def update_execution_agent(
    agent_id: UUID,
    payload: ExecutionAgentUpdateRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id, access="configure")
    if agent.revoked_at is not None:
        raise ApiError(status.HTTP_409_CONFLICT, "executionAgent.revoked")
    if agent.integrated and payload.model_fields_set & {"auto_update_enabled", "sudo_credential_id"}:
        raise ApiError(status.HTTP_403_FORBIDDEN, "executionAgent.managed")
    changed = False
    auto_update_changed = False
    for field in payload.model_fields_set:
        if field == "sudo_credential_id":
            await _validate_sudo_credential(db, user.id, payload.sudo_credential_id)
        value = getattr(payload, field)
        if (value is not None or field in {"auto_update_enabled", "sudo_credential_id"}) and getattr(agent, field) != value:
            setattr(agent, field, value)
            changed = True
            auto_update_changed |= field in {"auto_update_enabled", "sudo_credential_id"}
    if changed:
        agent.revision += 1
        agent.updated_at = datetime.now(UTC)
    await db.commit()
    if auto_update_changed:
        schedule_auto_updates(agent.id)
    return _agent_payload(agent)


@router.post("/{agent_id}/pairing-token")
async def create_execution_agent_pairing_token(
    agent_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    response: Response,
    payload: Annotated[PairingTokenRequest | None, Body()] = None,
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id, access="manage")
    if agent.revoked_at is not None:
        raise ApiError(status.HTTP_409_CONFLICT, "executionAgent.revoked")
    if agent.token_hash is not None:
        raise ApiError(status.HTTP_409_CONFLICT, "executionAgent.alreadyPaired")
    token = issue_pairing_token(agent, (payload or PairingTokenRequest()).pairing_token_duration_seconds)
    agent.revision += 1
    agent.updated_at = datetime.now(UTC)
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return _pairing_envelope(agent, token)


async def _disconnect(db: AsyncSession, agent: ExecutionAgent) -> None:
    preferences = await SettingsStore.load(db, UserPreferences, user_id=agent.user_id, for_update=True)
    if preferences.default_execution_agent_id == agent.id:
        preferences.default_execution_agent_id = None
        await SettingsStore.save(db, preferences, user_id=agent.user_id)
    agent.sudo_credential_id = None
    await lifecycle.commit_and_revoke_live_capabilities(db, agent.id)


@router.delete("/{agent_id}/pairing")
async def unpair_execution_agent(
    agent_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    agent = await _owned_agent(db, user.id, agent_id, access="manage")
    if any(value is not None for value in (
        agent.token_hash, agent.token_is_legacy, agent.registration_token_hash, agent.registration_expires_at,
    )):
        agent.token_hash = agent.token_is_legacy = None
        agent.registration_token_hash = agent.registration_expires_at = None
        agent.revision += 1
        agent.updated_at = datetime.now(UTC)
    await _disconnect(db, agent)
    return _agent_payload(agent)


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_execution_agent(
    agent_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> None:
    agent = await _owned_agent(db, user.id, agent_id, access="manage")
    if agent.revoked_at is None:
        agent.revoked_at = datetime.now(UTC)
        agent.revision += 1
    await _disconnect(db, agent)


def _bearer_token(websocket: WebSocket) -> str | None:
    scheme, _, token = websocket.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token and " " not in token else None


async def _authenticate(token: str | None) -> tuple[UUID, str] | None:
    if token is None:
        return None
    token_hash = hash_token(token)
    async with AsyncSessionFactory() as db:
        settings = await SettingsStore.load(db, GeneralSettings)
        agent_id = await db.scalar(
            select(ExecutionAgent.id).where(
                ExecutionAgent.token_hash == token_hash,
                ExecutionAgent.revoked_at.is_(None),
                allowed_agents(settings),
            )
        )
    return (agent_id, token_hash) if agent_id is not None else None


async def _register_snapshot(
    agent_id: UUID, authenticated_token_hash: str, hello: HelloMessage
) -> UUID | None:
    operations = sorted(hello.effective_operations)
    async with AsyncSessionFactory() as db:
        agent = await db.scalar(
            select(ExecutionAgent)
            .where(
                ExecutionAgent.id == agent_id,
                ExecutionAgent.token_hash == authenticated_token_hash,
            )
            .with_for_update()
        )
        if agent is None or agent.revoked_at is not None:
            return None
        if not enabled(agent, await SettingsStore.load(db, GeneralSettings)):
            return None
        signed = hello.protocol_version == PROTOCOL_VERSION
        if agent.signing_required and not signed:
            return None
        owner_id = agent.user_id
        changed = (
            agent.signing_required != signed
            or agent.agent_version != hello.agent_version
            or agent.computer_name != hello.computer_name
            or agent.platform != hello.platform
            or agent.operations != operations
            or agent.home_directory != hello.home_directory
        )
        agent.signing_required = signed
        agent.agent_version = hello.agent_version
        agent.computer_name = hello.computer_name
        agent.platform = hello.platform
        agent.operations = operations
        agent.home_directory = hello.home_directory
        agent.last_connected_at = datetime.now(UTC)
        if changed:
            agent.revision += 1
        await db.commit()
        return owner_id


@router.websocket("/connect")
async def connect_execution_agent(websocket: WebSocket) -> None:
    authentication = await _authenticate(_bearer_token(websocket))
    if authentication is None:
        await websocket.close(code=4401, reason="Authentication required")
        return
    authenticated_id, authenticated_token_hash = authentication
    await websocket.accept()
    registered = False
    try:
        raw = await websocket.receive_text()
        if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise ExecutionAgentError("executionAgent.protocolError")
        hello = HelloMessage.model_validate_json(raw)
        # A concurrent v1 handshake must not publish after a v2 upgrade or revocation.
        async with lifecycle.registration_lock(authenticated_id):
            owner_id = (await _register_snapshot(authenticated_id, authenticated_token_hash, hello)
                        if hello.agent_id == authenticated_id else None)
            if owner_id is None:
                await websocket.close(code=4403, reason="Agent access rejected")
                return
            await execution_agent_connections.register(hello, websocket, owner_id=owner_id)
            wake_registered(authenticated_id)
            registered = True
        schedule_auto_updates(authenticated_id)
        while True:
            await execution_agent_connections.receive(
                authenticated_id, websocket, await websocket.receive_text()
            )
    except WebSocketDisconnect:
        pass
    except (ExecutionAgentError, ValidationError, ValueError, json.JSONDecodeError) as exc:
        code = exc.code if isinstance(exc, ExecutionAgentError) else "executionAgent.protocolError"
        if registered:
            await execution_agent_connections.unregister(
                authenticated_id, websocket, error_code=code
            )
            registered = False
        try:
            await websocket.close(code=4400, reason="Invalid MatoLoop Agent protocol")
        except RuntimeError:
            pass
    finally:
        if registered:
            await execution_agent_connections.unregister(authenticated_id, websocket)

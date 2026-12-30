from __future__ import annotations

import logging
import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.integration_access import SettingsApiScope, _load_scoped_integrations
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import group_access
from mato_loop_backend.integrations.microsoft365.client import (
    MAX_DRIVE_FILE_BYTES,
    GraphClient,
    Microsoft365Config,
    Microsoft365Error,
)
from mato_loop_backend.integrations.microsoft365.oauth import (
    CALLBACK_PATH,
    LoginAttempt,
    OAuthCredential,
    access_token,
    credential_payload,
    delegated_payload,
    oauth_logins,
    user_scoped,
)
from mato_loop_backend.integrations.microsoft365.onedrive import (
    accessible_roots,
    child_path,
    folder_children,
    inspect_item,
    require_drive_access,
)
from mato_loop_backend.integrations.microsoft365.onedrive import (
    payload as drive_payload,
)
from mato_loop_backend.integrations.microsoft365.onedrive import (
    reference as drive_reference,
)
from mato_loop_backend.integrations.microsoft365.service import Microsoft365Service
from mato_loop_backend.integrations.service import IntegrationSettingsError
from mato_loop_backend.models import UserAccount
from mato_loop_backend.public_url import resolve_public_base_url
from mato_loop_backend.security import hash_token, load_credential, require_user
from mato_loop_backend.settings import (
    GeneralSettings,
    InstanceLimits,
    IntegrationAdapterAvailability,
    IntegrationInstance,
    IntegrationSettings,
    SettingsStore,
)

router = APIRouter(prefix="/integrations/microsoft365", dependencies=[Depends(require_user)])
callback_router = APIRouter(prefix="/integrations/microsoft365")
logger = logging.getLogger(__name__)
Db = Annotated[AsyncSession, Depends(get_db_session)]
User = Annotated[UserAccount, Depends(require_user)]


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    config: Microsoft365Config
    enabled: bool = True
    client_secret: str | None = Field(default=None, min_length=1, max_length=10_000)


class UserPreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signature_html: str = Field(default="", max_length=750_000)
    allow_drafts: bool = False
    allow_send: bool = False
    allow_delete: bool = False
    read_calendar: bool = False
    write_calendar: bool = False
    delete_calendar: bool = False
    read_tasks: bool = False
    write_tasks: bool = False
    delete_tasks: bool = False
    read_files: bool = False
    write_files: bool = False
    file_access: Literal["all", "folders"] = "folders"
    file_folders: list[str] = Field(default_factory=list, max_length=50)


def _api_error(exc: Microsoft365Error | IntegrationSettingsError) -> ApiError:
    logger.warning("Microsoft 365 operation failed: %s", exc.code)
    code = exc.code
    status = (
        404
        if code in {
            "integration.notFound",
            "integration.remoteNotFound",
            "microsoft365.loginExpired",
        }
        else 409
        if code
        in {
            "integration.changed",
            "integration.operationUnsupported",
            "integration.permissionDenied",
            "integration.staleReference",
            "microsoft365.featureDisabled",
            "microsoft365.loginBusy",
            "microsoft365.authorizationRequired",
        }
        else 422
        if code in {"microsoft365.configurationInvalid", "tool.invalidArguments"}
        else 413
        if code in {"integration.attachmentTooLarge", "integration.responseTooLarge"}
        else 429
        if code == "microsoft365.throttled"
        else 502
    )
    return ApiError(status, code)


async def _settings(
    db: AsyncSession, scope: SettingsApiScope, user: UserAccount, *, mutation=False
):
    return await _load_scoped_integrations(
        db,
        scope,
        user,
        mutation=mutation,
        adapter_type="microsoft_graph",
    )


def _instance(settings, integration_id: UUID) -> IntegrationInstance:
    instance = Microsoft365Service._find(settings, integration_id)
    if instance is None:
        raise ApiError(404, "integration.notFound")
    return instance


def _session_hash(request: Request) -> str:
    return hash_token(request.cookies.get(get_runtime_config().session_cookie_name, ""))


async def _callback_uri(db: AsyncSession, request: Request) -> str:
    settings = await SettingsStore.load(db, GeneralSettings)
    try:
        base, _source = resolve_public_base_url(settings.public_base_url, request)
        url = httpx.URL(base)
        if url.scheme != "https" and not (url.scheme == "http" and url.host == "localhost"):
            raise ValueError("A browser callback requires HTTPS or localhost")
        return base + CALLBACK_PATH
    except ValueError as exc:
        raise Microsoft365Error("microsoft365.configurationInvalid") from exc


async def _payload(
    db, instance: IntegrationInstance, *, user_id: UUID, scope: str, personal: bool = False
) -> dict:
    config = Microsoft365Config.model_validate(instance.config)
    if user_scoped(instance):
        shared = credential_payload(
            await load_credential(
                db, instance.credential_id, owner_id=None, populate_existing=True
            ),
            config.model_copy(update={"signature_html": ""}),
        )
        if not personal:
            credential = OAuthCredential(
                config=config.model_copy(
                    update={"signature_html": "", "user_scoped": True}
                )
            )
        else:
            credential, _record = await delegated_payload(db, instance, user_id)
    else:
        record = await load_credential(
            db, instance.credential_id, owner_id=instance.owner_id
        )
        shared = credential = credential_payload(record, config)
    return {
        "id": str(instance.id),
        "name": instance.name,
        "integrationType": "microsoft365",
        "providerType": "microsoft_graph",
        "enabled": instance.enabled,
        "config": credential.config.model_dump(mode="json")
        if user_scoped(instance)
        else config.model_dump(mode="json"),
        "globalConfig": config.model_dump(mode="json")
        if user_scoped(instance)
        else None,
        "scope": scope,
        "userScoped": user_scoped(instance),
        "hasClientSecret": bool(shared.client_secret),
        "hasCredential": credential.tokens is not None,
        "authStatus": "authorized"
        if credential.tokens and not credential.authorization_required
        else "authorization_required",
    }


async def _require_connection(db: AsyncSession, user_id: UUID, integration_id: UUID) -> None:
    # A personal sign-in always targets an instance connection.
    if not (await group_access(db, user_id)).permits("integrations", integration_id):
        raise ApiError(404, "integration.notFound")


async def _global_instance(db: AsyncSession, integration_id: UUID):
    settings = await SettingsStore.load(db, IntegrationSettings)
    instance = Microsoft365Service._find(settings, integration_id)
    if instance is not None:
        instance.owner_id = None
    return instance


async def _login_instance(
    db: AsyncSession,
    integration_id: UUID,
    user: UserAccount,
    *,
    scope: SettingsApiScope,
) -> tuple[IntegrationInstance, UUID | None]:
    if scope == "instance":
        if not user.is_admin:
            raise ApiError(403, "auth.adminRequired")
        settings, _owner_id = await _settings(db, scope, user)
        _instance(settings, integration_id)
        raise ApiError(409, "microsoft365.userLoginRequired")

    availability = (
        await SettingsStore.load(db, IntegrationSettings)
    ).availability_for("microsoft_graph")
    if availability == IntegrationAdapterAvailability.DISABLED:
        raise ApiError(409, "integration.adapterDisabled")
    await _require_connection(db, user.id, integration_id)
    instance = await _global_instance(db, integration_id)
    if (
        instance is None
        or not user_scoped(instance)
        or not (
            availability == IntegrationAdapterAvailability.FULL
            or user.is_admin
            or availability == IntegrationAdapterAvailability.INSTANCE_ONLY
        )
    ):
        raise ApiError(404, "integration.notFound")
    return instance, None


async def _effective_account(
    db: AsyncSession, integration_id: UUID, user: UserAccount, *, scope: SettingsApiScope,
) -> tuple[IntegrationInstance, Microsoft365Config]:
    instance, _owner_id = await _login_instance(db, integration_id, user, scope=scope)
    if not instance.enabled:
        raise ApiError(404, "integration.notFound")
    payload, _record = await delegated_payload(db, instance, user.id)
    config = payload.config
    return instance.model_copy(update={
        "owner_id": user.id,
        "config": config.model_dump(mode="json"),
    }), config


@router.get("")
async def connections(db: Db, user: User, scope: SettingsApiScope = "personal"):
    global_settings = await SettingsStore.load(db, IntegrationSettings)
    availability = global_settings.availability_for("microsoft_graph")
    if availability == IntegrationAdapterAvailability.DISABLED:
        raise ApiError(409, "integration.adapterDisabled")
    if scope == "instance":
        settings, _owner = await _load_scoped_integrations(db, scope, user)
        items = [(item, "instance") for item in settings.instances]
    else:
        access = await group_access(db, user.id)
        items = [
            (item, "instance")
            for item in global_settings.instances
            if item.integration_type == "microsoft365"
            and item.adapter_type == "microsoft_graph"
            and user_scoped(item)
            and access.permits("integrations", item.id)
        ]
    try:
        accounts = [
            await _payload(
                db, item, user_id=user.id, scope=item_scope, personal=scope == "personal",
            )
            for item, item_scope in items
            if item.integration_type == "microsoft365" and item.adapter_type == "microsoft_graph"
        ]
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc
    return {"configured": bool(accounts), "accounts": accounts}


@router.post("", status_code=201)
async def create_connection(
    payload: ConnectionRequest, db: Db, user: User, scope: SettingsApiScope = "personal"
):
    if scope == "personal":
        raise ApiError(409, "microsoft365.personalConfigurationUnsupported")
    _current, owner_id = await _settings(db, scope, user, mutation=True)
    try:
        await Microsoft365Service.save(
            db,
            owner_id=owner_id,
            integration_id=None,
            **payload.model_dump(exclude={"config"}),
            config=payload.config,
        )
    except (Microsoft365Error, IntegrationSettingsError) as exc:
        await db.rollback()
        raise _api_error(exc) from exc
    return {"status": "ok"}


@router.put("/{integration_id}")
async def update_connection(
    integration_id: UUID,
    payload: ConnectionRequest,
    db: Db,
    user: User,
    scope: SettingsApiScope = "personal",
):
    if scope == "personal":
        raise ApiError(409, "microsoft365.personalConfigurationUnsupported")
    _current, owner_id = await _settings(db, scope, user, mutation=True)
    try:
        await Microsoft365Service.save(
            db,
            owner_id=owner_id,
            integration_id=integration_id,
            **payload.model_dump(exclude={"config"}),
            config=payload.config,
        )
    except (Microsoft365Error, IntegrationSettingsError) as exc:
        await db.rollback()
        raise _api_error(exc) from exc
    return {"status": "ok"}


@router.patch("/{integration_id}/preferences")
async def update_preferences(
    integration_id: UUID,
    payload: UserPreferencesRequest,
    db: Db,
    user: User,
    scope: SettingsApiScope = "personal",
):
    if scope != "personal":
        raise ApiError(409, "microsoft365.userLoginRequired")
    instance, owner_id = await _login_instance(
        db, integration_id, user, scope=scope
    )
    if owner_id is not None:
        raise ApiError(422, "microsoft365.configurationInvalid")
    try:
        config = Microsoft365Config.model_validate({
            **instance.config,
            **payload.model_dump(),
        })
        config, authorization_changed = await Microsoft365Service.save_user_preferences(
            db, integration_id, user_id=user.id, config=config
        )
    except (Microsoft365Error, IntegrationSettingsError) as exc:
        await db.rollback()
        raise _api_error(exc) from exc
    except ValueError as exc:
        await db.rollback()
        raise _api_error(
            Microsoft365Error("microsoft365.configurationInvalid")
        ) from exc
    return {
        "config": config.model_dump(mode="json"),
        "authStatus": "authorization_required"
        if authorization_changed
        else "unchanged",
    }


@router.delete("/{integration_id}", status_code=204)
async def delete_connection(
    integration_id: UUID, db: Db, user: User, scope: SettingsApiScope = "personal"
):
    if scope == "personal":
        raise ApiError(403, "auth.adminRequired")
    _current, owner_id = await _settings(db, scope, user, mutation=True)
    try:
        await Microsoft365Service.delete(db, integration_id, owner_id=owner_id)
    except IntegrationSettingsError as exc:
        await db.rollback()
        raise _api_error(exc) from exc


@router.post("/{integration_id}/disconnect")
async def disconnect(
    integration_id: UUID, db: Db, user: User, scope: SettingsApiScope = "personal"
):
    instance, owner_id = await _login_instance(db, integration_id, user, scope=scope)
    try:
        await Microsoft365Service.disconnect(
            db, integration_id, owner_id=owner_id, user_id=user.id
        )
    except (Microsoft365Error, IntegrationSettingsError) as exc:
        await db.rollback()
        raise _api_error(exc) from exc
    return {"status": "ok"}


@router.post("/{integration_id}/test")
async def test_connection(
    integration_id: UUID, db: Db, user: User, scope: SettingsApiScope = "personal"
):
    try:
        instance, config = await _effective_account(db, integration_id, user, scope=scope)
        await db.rollback()
        graph = GraphClient(await access_token(instance))
        await graph.get("/me/mailFolders/inbox", params={"$select": "id"})
        if config.read_files:
            await accessible_roots(graph, config)
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc
    return {"status": "ok"}


async def _onedrive_account(
    db: AsyncSession,
    user: UserAccount,
    integration_id: UUID,
) -> tuple[IntegrationInstance, Microsoft365Config, GraphClient]:
    try:
        instance, config = await _effective_account(db, integration_id, user, scope="personal")
        if not config.read_files:
            raise ApiError(409, "microsoft365.featureDisabled")
        return instance, config, GraphClient(await access_token(instance))
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.get("/{integration_id}/onedrive/roots")
async def onedrive_roots(
    integration_id: UUID,
    db: Db,
    user: User,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    try:
        items = await accessible_roots(graph, config)
        return {"items": [drive_payload(item, config) for item in items]}
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.get("/{integration_id}/onedrive/folders")
async def onedrive_folders(
    integration_id: UUID,
    db: Db,
    user: User,
    path: Annotated[str, Query(max_length=8192)] = "/",
):
    """Folder picker for the user's own settings; ignores the saved folder selection."""
    _instance_value, _config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    try:
        items, truncated = await folder_children(graph, path)
        return {"items": items, "truncated": truncated}
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.get("/{integration_id}/onedrive/items")
async def onedrive_items(
    integration_id: UUID,
    db: Db,
    user: User,
    parent_id: Annotated[str, Query(alias="parentId", min_length=1, max_length=4096)],
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    cursor: Annotated[str | None, Query(min_length=1, max_length=32_000)] = None,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    try:
        parent = await inspect_item(graph, config, parent_id)
        if parent.folder is None:
            raise Microsoft365Error("tool.invalidArguments")
        items, next_link = await graph.drive_children(
            folder=parent, limit=limit, cursor=cursor,
        )
        return {
            "items": [
                drive_payload(item, config)
                for item in items
                if item.remoteItem is None
            ],
            "nextCursor": next_link,
        }
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.get("/{integration_id}/onedrive/items/{item_id}")
async def onedrive_item(
    integration_id: UUID,
    item_id: str,
    db: Db,
    user: User,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    try:
        return {
            "item": drive_payload(
                await inspect_item(graph, config, item_id),
                config,
            ),
        }
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.get("/{integration_id}/onedrive/items/{item_id}/content")
async def onedrive_content(
    integration_id: UUID,
    item_id: str,
    db: Db,
    user: User,
    output_format: Annotated[Literal["pdf"] | None, Query(alias="format")] = None,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    try:
        item = await inspect_item(graph, config, item_id)
        if item.folder is not None or item.size > MAX_DRIVE_FILE_BYTES:
            raise Microsoft365Error(
                "integration.operationUnsupported"
                if item.folder is not None
                else "integration.attachmentTooLarge"
            )
        convert = output_format == "pdf"
        data = await graph.download_drive_item(
            item.id, max_bytes=MAX_DRIVE_FILE_BYTES, convert_to_pdf=convert,
        )
        name = item.name.rsplit(".", 1)[0] + ".pdf" if convert else item.name
        filename = quote(name, safe="")
        media_type = (
            "application/pdf" if convert
            else item.file.mimeType if item.file and item.file.mimeType
            else "application/octet-stream"
        )
        return Response(
            data,
            media_type=media_type,
            headers={
                "Cache-Control": "private, no-store",
                "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                "ETag": item.eTag or "",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


async def _read_onedrive_upload(upload: UploadFile, max_bytes: int) -> bytes:
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ApiError(413, "integration.attachmentTooLarge")
    return data


@router.put("/{integration_id}/onedrive/items/{item_id}/content")
async def replace_onedrive_content(
    integration_id: UUID,
    item_id: str,
    file: Annotated[UploadFile, File()],
    db: Db,
    user: User,
    expected_etag: Annotated[str | None, Header(alias="If-Match")] = None,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    if not config.write_files:
        raise ApiError(409, "microsoft365.featureDisabled")
    limits = await SettingsStore.load(db, InstanceLimits)
    try:
        item = await inspect_item(graph, config, item_id, write=True)
        if item.folder is not None:
            raise Microsoft365Error("integration.operationUnsupported")
        if not expected_etag or not item.eTag or expected_etag != item.eTag:
            raise Microsoft365Error("integration.staleReference")
        try:
            data = await _read_onedrive_upload(
                file, min(MAX_DRIVE_FILE_BYTES, limits.max_upload_bytes),
            )
        finally:
            await file.close()
        updated = await graph.upload_drive_item(
            data, item_id=item.id, etag=item.eTag,
        )
        return {"item": drive_payload(updated, config)}
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.post("/{integration_id}/onedrive/items")
async def create_onedrive_item(
    integration_id: UUID,
    file: Annotated[UploadFile, File()],
    parent_id: Annotated[str, Form(min_length=1, max_length=4096)],
    db: Db,
    user: User,
):
    _instance_value, config, graph = await _onedrive_account(
        db, user, integration_id,
    )
    if not config.write_files:
        raise ApiError(409, "microsoft365.featureDisabled")
    name = re.split(r"[/\\]", file.filename or "")[-1].strip()
    if (
        not name
        or name in {".", ".."}
        or len(name) > 255
        or any(ord(character) < 32 for character in name)
    ):
        raise ApiError(422, "tool.invalidArguments", field="file")
    limits = await SettingsStore.load(db, InstanceLimits)
    try:
        parent = await inspect_item(graph, config, parent_id, write=True)
        if parent.folder is None:
            raise Microsoft365Error("tool.invalidArguments")
        parent_reference = drive_reference(parent, config)
        require_drive_access(
            config, child_path(parent_reference, name), write=True,
        )
        try:
            data = await _read_onedrive_upload(
                file, min(MAX_DRIVE_FILE_BYTES, limits.max_upload_bytes),
            )
        finally:
            await file.close()
        created = await graph.upload_drive_item(
            data, parent_id=parent.id, name=name,
        )
        return {"item": drive_payload(created, config)}
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@router.post("/{integration_id}/login", status_code=201)
async def start_login(
    integration_id: UUID,
    request: Request,
    response: Response,
    db: Db,
    user: User,
    scope: SettingsApiScope = "personal",
):
    response.headers["Cache-Control"] = "no-store"
    instance, owner_id = await _login_instance(db, integration_id, user, scope=scope)
    if not instance.enabled:
        raise ApiError(422, "microsoft365.configurationInvalid")
    try:
        config = Microsoft365Config.model_validate(instance.config)
        if user_scoped(instance):
            payload, _record = await delegated_payload(db, instance, user.id)
        else:
            record = await load_credential(
                db, instance.credential_id, owner_id=owner_id
            )
            payload = credential_payload(record, config)
        if config.auth_flow == "browser" and not payload.client_secret:
            raise Microsoft365Error("microsoft365.configurationInvalid")
        callback_uri = await _callback_uri(db, request) if config.auth_flow == "browser" else None
        attempt = LoginAttempt(
            user.id,
            _session_hash(request),
            instance.model_copy(deep=True),
            payload.model_copy(update={"tokens": None, "expires_at": 0}),
            redirect_uri=callback_uri,
        )
        await db.rollback()
        return await oauth_logins.start(attempt)
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc


@callback_router.post("/oauth/callback")
async def login_callback(
    state: Annotated[str, Form(max_length=256)] = "",
    code: Annotated[str | None, Form(max_length=10_000)] = None,
    error: Annotated[str | None, Form(max_length=256)] = None,
):
    try:
        oauth_logins.callback(state, code, error)
        message = "Kehre zu MatoLoop zurück, um die Anmeldung abzuschließen. Du kannst diesen Tab schließen."
        status = 200
    except Microsoft365Error:
        message = "Diese Anmeldung ist abgelaufen. Starte die Anmeldung in MatoLoop erneut."
        status = 400
    return HTMLResponse(
        '<!doctype html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<title>Microsoft-365-Anmeldung</title><p>" + message + "</p></html>",
        status_code=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        },
    )


@router.post("/oauth/attempts/{attempt_id}/finish")
async def finish_login(attempt_id: str, request: Request, response: Response, db: Db, user: User):
    response.headers["Cache-Control"] = "no-store"
    try:
        attempt = oauth_logins.get(attempt_id, user.id, _session_hash(request))
        await _require_connection(db, user.id, attempt.instance.id)
        if attempt.lock.locked():
            return {"status": "pending", "interval": attempt.interval}
        async with attempt.lock:
            await db.rollback()
            if not await oauth_logins.poll(attempt):
                return {"status": "pending", "interval": attempt.interval}
            # Recheck live availability and the full original binding before saving tokens.
            await db.refresh(user)
            await _require_connection(db, user.id, attempt.instance.id)
            availability = (
                await SettingsStore.load(db, IntegrationSettings)
            ).availability_for("microsoft_graph")
            if availability == IntegrationAdapterAvailability.DISABLED or (
                not user_scoped(attempt.instance)
                and availability != IntegrationAdapterAvailability.FULL
                and not user.is_admin
            ):
                raise ApiError(
                    409,
                    "integration.adapterDisabled"
                    if availability == IntegrationAdapterAvailability.DISABLED
                    else "integration.personalAdapterDisabled",
                )
            await Microsoft365Service.authorize(db, attempt)
            oauth_logins.attempts.pop(attempt.id, None)
            return {"status": "authorized", "integrationId": str(attempt.instance.id)}
    except (Microsoft365Error, IntegrationSettingsError) as exc:
        await db.rollback()
        raise _api_error(exc) from exc


@router.delete("/oauth/attempts/{attempt_id}", status_code=204)
async def cancel_login(attempt_id: str, request: Request, user: User):
    try:
        attempt = oauth_logins.get(attempt_id, user.id, _session_hash(request))
        if attempt.lock.locked():
            raise Microsoft365Error("microsoft365.loginBusy")
        oauth_logins.attempts.pop(attempt.id, None)
    except Microsoft365Error as exc:
        raise _api_error(exc) from exc

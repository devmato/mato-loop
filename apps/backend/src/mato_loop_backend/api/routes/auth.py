from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Cookie, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.auth import (
    ExternalAccountUnavailableError,
    ExternalIdentityConflictError,
    LocalAuthProvider,
    link_external_identity,
    resolve_external_identity,
)
from mato_loop_backend.auth.entra import (
    CALLBACK_PATH,
    LOGIN_COOKIE_NAME,
    LOGIN_TTL_SECONDS,
    EntraAuthError,
    entra_logins,
)
from mato_loop_backend.auth.identity import AuthenticatedIdentity, ExternalAuthenticationError
from mato_loop_backend.auth.login_providers import (
    LOGIN_PROVIDER_TYPES,
    provider_configuration,
    provider_for_id,
    provider_option,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import GroupAccess, group_access
from mato_loop_backend.models import AuthenticationProvider, LoginSession, UserAccount
from mato_loop_backend.public_url import resolve_public_base_url
from mato_loop_backend.security import (
    create_login_session,
    hash_password,
    hash_token,
    remove_login_session,
    require_admin,
    require_user,
)
from mato_loop_backend.settings import (
    AgentProfilesSettings,
    GeneralSettings,
    SettingsStore,
    ToolSettings,
)
from mato_loop_backend.settings.models import PublicModelSwitch, SessionTrustOnSwitch

router = APIRouter(prefix="/auth")
config = get_runtime_config()


class CredentialsRequest(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=10, max_length=1024)


class LoginRequest(BaseModel):
    username: str = Field(max_length=120)
    password: str = Field(max_length=1024)


class AuthStatusResponse(BaseModel):
    setup_required: bool
    authenticated: bool
    user_id: str | None = None
    username: str | None = None
    is_admin: bool = False
    group_id: str | None = Field(default=None, serialization_alias="groupId")
    group_permissions: GroupAccess | None = Field(default=None, serialization_alias="groupPermissions")
    performance_diagnostics_enabled: bool = False
    has_local_password: bool = True
    model_trust_enabled: bool = True
    public_model_switch: PublicModelSwitch = "warn"
    session_trust_on_switch: SessionTrustOnSwitch = "private"
    hide_session_trust: bool = False
    warn_chat_interactive_preview: bool = True
    warn_file_html_preview: bool = True


async def _identity_payload(db: AsyncSession, user: UserAccount) -> dict:
    settings = await SettingsStore.load(db, GeneralSettings)
    return {
        "userId": str(user.id),
        "groupId": user.group_id,
        "groupPermissions": (await group_access(db, user.id)).model_dump(mode="json"),
        "username": user.username,
        "isAdmin": user.is_admin,
        "performanceDiagnosticsEnabled": user.is_admin and user.debug_token_hash is not None,
        "hasLocalPassword": user.password_hash is not None,
        "modelTrustEnabled": settings.model_trust_enabled,
        "publicModelSwitch": settings.public_model_switch,
        "sessionTrustOnSwitch": settings.session_trust_on_switch,
        "hideSessionTrust": settings.hide_session_trust,
        "warnChatInteractivePreview": settings.warn_chat_interactive_preview,
        "warnFileHtmlPreview": settings.warn_file_html_preview,
    }


def _set_cookie(response: Response, token: str, expires_at: datetime) -> None:
    response.set_cookie(
        config.session_cookie_name,
        token,
        expires=expires_at,
        httponly=True,
        secure=config.secure_cookies,
        samesite="strict",
        path="/",
    )


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_token: Annotated[str | None, Cookie(alias=config.session_cookie_name)] = None,
) -> AuthStatusResponse:
    setup_required = (await db.scalar(select(func.count(UserAccount.id)))) == 0
    if setup_required or not session_token:
        return AuthStatusResponse(setup_required=setup_required, authenticated=False)
    try:
        user = await require_user(db=db, session_token=session_token)
    except ApiError:
        return AuthStatusResponse(setup_required=False, authenticated=False)
    settings = await SettingsStore.load(db, GeneralSettings)
    return AuthStatusResponse(
        setup_required=False,
        authenticated=True,
        user_id=str(user.id),
        username=user.username,
        performance_diagnostics_enabled=user.is_admin and user.debug_token_hash is not None,
        is_admin=user.is_admin,
        group_id=user.group_id,
        group_permissions=await group_access(db, user.id),
        has_local_password=user.password_hash is not None,
        model_trust_enabled=settings.model_trust_enabled,
        public_model_switch=settings.public_model_switch,
        session_trust_on_switch=settings.session_trust_on_switch,
        hide_session_trust=settings.hide_session_trust,
        warn_chat_interactive_preview=settings.warn_chat_interactive_preview,
        warn_file_html_preview=settings.warn_file_html_preview,
    )


@router.get("/options")
async def auth_options(
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, list[dict[str, str]]]:
    providers = [
        {"id": LocalAuthProvider.provider_id, "type": "local", "name": "Lokales Konto"}
    ]
    records = (await db.scalars(
        select(AuthenticationProvider).where(AuthenticationProvider.enabled.is_(True))
    )).all()
    for provider in records:
        if provider.provider_type not in LOGIN_PROVIDER_TYPES:
            continue
        try:
            await provider_configuration(db, provider)
        except EntraAuthError:
            continue
        providers.append(provider_option(provider))
    return {"providers": providers}


def _safe_return_to(value: str | None) -> str:
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        return "/"
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


async def _entra_callback_uri(db: AsyncSession, request: Request) -> str:
    settings = await SettingsStore.load(db, GeneralSettings)
    try:
        base, _source = resolve_public_base_url(settings.public_base_url, request)
        url = httpx.URL(base)
        if url.scheme != "https" and not (url.scheme == "http" and url.host == "localhost"):
            raise ValueError("A browser callback requires HTTPS or localhost")
        return base + CALLBACK_PATH
    except ValueError as exc:
        raise ApiError(503, "auth.externalLoginFailed") from exc


async def _external_start(
    request: Request,
    db: AsyncSession,
    *,
    provider_id: UUID,
    operation: Literal["login", "link", "test"],
    return_to: str | None,
    user: UserAccount | None = None,
) -> RedirectResponse:
    redirect_uri = await _entra_callback_uri(db, request)
    session_token = request.cookies.get(config.session_cookie_name)
    if operation != "login" and (user is None or not session_token):
        raise ApiError(401, "auth.notAuthenticated")
    try:
        provider = await provider_for_id(db, provider_id)
        if provider is None or (operation != "test" and not provider.enabled):
            raise EntraAuthError
        provider_config = await provider_configuration(db, provider)
        authorization_url, login_cookie = await entra_logins.start(
            provider_config,
            provider_id=provider.id,
            operation=operation,
            redirect_uri=redirect_uri,
            return_to=_safe_return_to(return_to),
            user_id=user.id if user else None,
            session_hash=hash_token(session_token) if user and session_token else None,
        )
    except EntraAuthError as exc:
        raise ApiError(503, exc.code) from exc
    response = RedirectResponse(authorization_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    response.set_cookie(
        LOGIN_COOKIE_NAME,
        login_cookie,
        max_age=LOGIN_TTL_SECONDS,
        httponly=True,
        secure=config.secure_cookies,
        samesite="lax",
        path="/api/auth/entra",
    )
    return response


@router.get("/external/{provider_id}/login")
async def external_login(
    provider_id: UUID,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    redirect: Annotated[str | None, Query(max_length=2048)] = None,
) -> RedirectResponse:
    return await _external_start(request, db, provider_id=provider_id, operation="login", return_to=redirect)


@router.get("/external/{provider_id}/link")
async def external_link(
    provider_id: UUID,
    request: Request,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    redirect: Annotated[str | None, Query(max_length=2048)] = None,
) -> RedirectResponse:
    return await _external_start(
        request, db, provider_id=provider_id, operation="link", return_to=redirect, user=user
    )


@router.get("/external/{provider_id}/test")
async def external_test(
    provider_id: UUID,
    request: Request,
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> RedirectResponse:
    return await _external_start(
        request, db, provider_id=provider_id, operation="test", return_to="/", user=user
    )


async def _complete_external_auth(
    db: AsyncSession,
    provider: AuthenticationProvider,
    identity: AuthenticatedIdentity,
    *,
    operation: Literal["login", "link", "test"],
    user_id: UUID | None,
    session_hash: str | None,
) -> tuple[str | None, datetime | None]:
    if operation != "login":
        user = await db.scalar(
            select(UserAccount).where(UserAccount.id == user_id).with_for_update()
        )
        if user is None or not user.is_active or (operation == "test" and not user.is_admin):
            raise ExternalAuthenticationError
        login = await db.scalar(
            select(LoginSession).where(
                LoginSession.token_hash == session_hash,
                LoginSession.scope == "browser",
                LoginSession.user_id == user_id,
                LoginSession.expires_at > datetime.now(UTC),
            ).with_for_update()
        )
        if login is None:
            raise ExternalAuthenticationError
        if operation == "link":
            await link_external_identity(db, user, provider, identity.subject)
    else:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('mato-loop-setup', 0))")
        )
        if not await db.scalar(select(func.count(UserAccount.id))):
            raise ExternalAccountUnavailableError
        user = await resolve_external_identity(db, provider, identity)
        user = await db.scalar(
            select(UserAccount)
            .where(UserAccount.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if user is None or not user.is_active:
        raise ExternalAccountUnavailableError
    if operation == "login":
        return await create_login_session(db, user)
    return None, None


@router.get("/entra/callback")
async def entra_callback(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    state: Annotated[str, Query(min_length=1, max_length=256)],
    code: Annotated[str | None, Query(max_length=4096)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> RedirectResponse:
    error_code = "auth.externalLoginFailed"
    return_to = "/login"
    token: str | None = None
    expires_at: datetime | None = None
    completed = False
    linking = False
    testing = False
    try:
        attempt = await entra_logins.validate(state, request.cookies.get(LOGIN_COOKIE_NAME))
        linking = attempt.operation == "link"
        testing = attempt.operation == "test"
        return_to = attempt.return_to if attempt.operation == "login" else "/"
        if error or not code:
            raise EntraAuthError
        provider = await provider_for_id(db, attempt.provider_id)
        if provider is None or (not testing and not provider.enabled):
            raise EntraAuthError
        provider_config = await provider_configuration(db, provider)
        if not secrets.compare_digest(
            attempt.configuration_tag, entra_logins.configuration_tag(provider_config)
        ):
            raise EntraAuthError
        identity = await entra_logins.exchange(provider_config, attempt, code)
        provider = await provider_for_id(db, attempt.provider_id, lock=True)
        if provider is None or (not testing and not provider.enabled):
            raise EntraAuthError
        current_config = await provider_configuration(db, provider)
        if not secrets.compare_digest(
            attempt.configuration_tag, entra_logins.configuration_tag(current_config)
        ):
            raise EntraAuthError
        token, expires_at = await _complete_external_auth(
            db, provider, identity, operation=attempt.operation,
            user_id=attempt.user_id, session_hash=attempt.session_hash,
        )
        await db.commit()
        completed = True
    except ExternalAuthenticationError as exc:
        await db.rollback()
        error_code = exc.code
    except ExternalAccountUnavailableError:
        await db.rollback()
        error_code = "auth.externalAccountUnavailable"
    except ExternalIdentityConflictError:
        await db.rollback()
        error_code = "auth.externalIdentityConflict"

    if testing:
        location = f"/admin/login-providers?providerTest={'success' if completed else 'failed'}"
    elif completed and linking:
        location = f"{_safe_return_to(return_to)}?authLinked=1"
    elif completed:
        location = _safe_return_to(return_to)
    elif linking:
        location = f"/?authError={error_code}"
    else:
        location = f"/login?authError={error_code}"
    response = RedirectResponse(
        location,
        status_code=status.HTTP_303_SEE_OTHER,
    )
    if token and expires_at:
        _set_cookie(response, token, expires_at)
    response.delete_cookie(LOGIN_COOKIE_NAME, path="/api/auth/entra")
    return response


@router.post("/setup", status_code=status.HTTP_201_CREATED)
async def setup(
    payload: CredentialsRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    username = payload.username.strip()
    if not username:
        raise ApiError(422, "validation.required", field="username")
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('mato-loop-setup', 0))")
    )
    if (await db.scalar(select(func.count(UserAccount.id)))) != 0:
        raise ApiError(status.HTTP_409_CONFLICT, "auth.setupCompleted")
    # Create the instance document; shipped profiles remain code-owned.
    await SettingsStore.save(db, AgentProfilesSettings())
    if await SettingsStore.load_optional(db, ToolSettings, for_update=True) is None:
        await SettingsStore.save(db, ToolSettings())
    user = UserAccount(
        username=username,
        password_hash=hash_password(payload.password),
        is_admin=True,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    token, expires_at = await create_login_session(db, user)
    await db.commit()
    _set_cookie(response, token, expires_at)
    return await _identity_payload(db, user)


@router.post("/login")
async def login(
    payload: LoginRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    user = await LocalAuthProvider.authenticate(db, payload.username, payload.password)
    if user is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.invalidCredentials")
    token, expires_at = await create_login_session(db, user)
    await db.commit()
    _set_cookie(response, token, expires_at)
    return await _identity_payload(db, user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_token: Annotated[str | None, Cookie(alias=config.session_cookie_name)] = None,
) -> Response:
    await remove_login_session(db, session_token)
    await db.commit()
    response.delete_cookie(config.session_cookie_name, path="/")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me")
async def me(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    return await _identity_payload(db, user)


@router.get("/debug-token")
async def debug_token_status(
    user: Annotated[UserAccount, Depends(require_admin)],
) -> dict[str, str | bool | None]:
    return {
        "configured": user.debug_token_hash is not None,
        "createdAt": user.debug_token_created_at.isoformat()
        if user.debug_token_created_at
        else None,
    }


@router.post("/debug-token")
async def create_debug_token(
    response: Response,
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, str]:
    token = secrets.token_urlsafe(48)
    user.debug_token_hash = hash_token(token)
    user.debug_token_created_at = datetime.now(UTC)
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"token": token, "createdAt": user.debug_token_created_at.isoformat()}


@router.delete("/debug-token", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_debug_token(
    user: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    user.debug_token_hash = None
    user.debug_token_created_at = None
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

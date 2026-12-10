from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit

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
    PROVIDER_NAME,
    EntraAuthError,
    ensure_provider,
    entra_logins,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import LoginSession, UserAccount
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
    has_local_password: bool = True
    model_trust_enabled: bool = True


def _identity_payload(user: UserAccount, model_trust_enabled: bool = True) -> dict[str, str | bool]:
    return {
        "userId": str(user.id),
        "username": user.username,
        "isAdmin": user.is_admin,
        "hasLocalPassword": user.password_hash is not None,
        "modelTrustEnabled": model_trust_enabled,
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
    return AuthStatusResponse(
        setup_required=False,
        authenticated=True,
        user_id=str(user.id),
        username=user.username,
        is_admin=user.is_admin,
        has_local_password=user.password_hash is not None,
        model_trust_enabled=(await SettingsStore.load(db, GeneralSettings)).model_trust_enabled,
    )


@router.get("/options")
async def auth_options() -> dict[str, list[dict[str, str]]]:
    providers = [
        {"id": LocalAuthProvider.provider_id, "type": "local", "name": "Lokales Konto"}
    ]
    if config.entra_configured:
        providers.append(
            {
                "id": "entra",
                "type": "oidc",
                "name": PROVIDER_NAME,
                "signInUrl": "/api/auth/entra/login",
                "linkUrl": "/api/auth/entra/link",
            }
        )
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


async def _entra_start(
    request: Request,
    db: AsyncSession,
    *,
    return_to: str | None,
    user: UserAccount | None = None,
) -> RedirectResponse:
    redirect_uri = await _entra_callback_uri(db, request)
    session_token = request.cookies.get(config.session_cookie_name)
    if user is not None and not session_token:
        raise ApiError(401, "auth.notAuthenticated")
    try:
        authorization_url, login_cookie = await entra_logins.start(
            config,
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


@router.get("/entra/login")
async def entra_login(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    redirect: Annotated[str | None, Query(max_length=2048)] = None,
) -> RedirectResponse:
    return await _entra_start(request, db, return_to=redirect)


@router.get("/entra/link")
async def entra_link(
    request: Request,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    redirect: Annotated[str | None, Query(max_length=2048)] = None,
) -> RedirectResponse:
    return await _entra_start(request, db, return_to=redirect, user=user)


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
    try:
        attempt = await entra_logins.validate(state, request.cookies.get(LOGIN_COOKIE_NAME))
        linking = attempt.user_id is not None
        return_to = attempt.return_to if attempt.user_id is None else "/"
        if error or not code:
            raise EntraAuthError
        identity = await entra_logins.exchange(config, attempt, code)
        provider = await ensure_provider(db, config)
        if attempt.user_id is not None:
            user = await db.scalar(
                select(UserAccount).where(UserAccount.id == attempt.user_id).with_for_update()
            )
            if user is None or not user.is_active:
                raise EntraAuthError
            login = await db.scalar(
                select(LoginSession).where(
                    LoginSession.token_hash == attempt.session_hash,
                    LoginSession.user_id == attempt.user_id,
                    LoginSession.expires_at > datetime.now(UTC),
                ).with_for_update()
            )
            if login is None:
                raise EntraAuthError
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
        if attempt.user_id is None:
            token, expires_at = await create_login_session(db, user)
        await db.commit()
        completed = True
    except EntraAuthError as exc:
        await db.rollback()
        error_code = exc.code
    except ExternalAccountUnavailableError:
        await db.rollback()
        error_code = "auth.externalAccountUnavailable"
    except ExternalIdentityConflictError:
        await db.rollback()
        error_code = "auth.externalIdentityConflict"

    if completed and linking:
        location = f"{_safe_return_to(return_to)}?authLinked=entra"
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
) -> dict[str, str | bool]:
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
    return _identity_payload(user, (await SettingsStore.load(db, GeneralSettings)).model_trust_enabled)


@router.post("/login")
async def login(
    payload: LoginRequest,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, str | bool]:
    user = await LocalAuthProvider.authenticate(db, payload.username, payload.password)
    if user is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.invalidCredentials")
    token, expires_at = await create_login_session(db, user)
    await db.commit()
    _set_cookie(response, token, expires_at)
    return _identity_payload(user, (await SettingsStore.load(db, GeneralSettings)).model_trust_enabled)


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
) -> dict[str, str | bool]:
    return _identity_payload(user, (await SettingsStore.load(db, GeneralSettings)).model_trust_enabled)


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

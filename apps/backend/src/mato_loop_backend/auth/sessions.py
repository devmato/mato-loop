from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Cookie, Depends, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import require_group_permission
from mato_loop_backend.models import LoginSession, UserAccount


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_browser_session_token(token: str | None) -> bool:
    # Browser session tokens are URL-safe. Reject legacy Outlook hash-domain prefixes.
    return bool(token) and all(c.isascii() and (c.isalnum() or c in "-_") for c in token)


async def create_login_session(db: AsyncSession, user: UserAccount) -> tuple[str, datetime]:
    if not user.is_active:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.accountDisabled")
    config = get_runtime_config()
    token = secrets.token_urlsafe(48)
    expires_at = datetime.now(UTC) + timedelta(days=config.session_duration_days)
    db.add(LoginSession(user_id=user.id, token_hash=hash_token(token), expires_at=expires_at))
    await db.flush()
    return token, expires_at


async def require_login_session(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_token: Annotated[
        str | None, Cookie(alias=get_runtime_config().session_cookie_name)
    ] = None,
) -> LoginSession:
    if not session_token or not is_browser_session_token(session_token):
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.notAuthenticated")
    return await require_scoped_login(db, session_token, scope="browser")


async def require_scoped_login(
    db: AsyncSession, token: str, *, scope: Literal["browser", "outlook"]
) -> LoginSession:
    login = await db.scalar(
        select(LoginSession).where(
            LoginSession.token_hash == hash_token(token),
            LoginSession.scope == scope,
            LoginSession.expires_at > datetime.now(UTC),
        )
    )
    if login is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.sessionExpired")
    return login


async def require_user(
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_token: Annotated[
        str | None, Cookie(alias=get_runtime_config().session_cookie_name)
    ] = None,
) -> UserAccount:
    return await login_user(db, await require_login_session(db, session_token))


async def login_user(db: AsyncSession, login: LoginSession) -> UserAccount:
    user = await db.get(UserAccount, login.user_id)
    if user is None:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.userMissing")
    if not user.is_active:
        raise ApiError(status.HTTP_401_UNAUTHORIZED, "auth.accountDisabled")
    return user


def require_feature(permission: str):
    async def check(
        user: Annotated[UserAccount, Depends(require_user)],
        db: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> None:
        await require_group_permission(db, user.id, permission)

    return check


async def require_admin(
    user: Annotated[UserAccount, Depends(require_user)],
) -> UserAccount:
    if not user.is_admin:
        raise ApiError(status.HTTP_403_FORBIDDEN, "auth.adminRequired")
    return user


async def revoke_login_sessions(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(delete(LoginSession).where(LoginSession.user_id == user_id))


async def remove_login_session(db: AsyncSession, token: str | None) -> None:
    if token and is_browser_session_token(token):
        await db.execute(
            delete(LoginSession).where(
                LoginSession.token_hash == hash_token(token), LoginSession.scope == "browser"
            )
        )

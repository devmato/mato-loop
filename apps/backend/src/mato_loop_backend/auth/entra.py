from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
from typing import Any, Literal
from uuid import UUID

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.auth.identity import AuthenticatedIdentity
from mato_loop_backend.config import RuntimeConfig
from mato_loop_backend.models import AuthenticationProvider

PROVIDER_TYPE = "entra"
PROVIDER_NAME = "Microsoft 365"
CALLBACK_PATH = "/api/auth/entra/callback"
LOGIN_COOKIE_NAME = "mato_loop_entra_login"
LOGIN_TTL_SECONDS = 600
MAX_LOGIN_COOKIE_LENGTH = 3800
logger = logging.getLogger(__name__)


class EntraAuthError(Exception):
    def __init__(self, code: str = "auth.externalLoginFailed") -> None:
        super().__init__(code)
        self.code = code


class EntraLogin(BaseModel):
    purpose: Literal["entra-login"] = "entra-login"
    state: str
    nonce: str
    verifier: str = Field(repr=False)
    redirect_uri: str
    return_to: str
    session_hash: str | None = Field(default=None, repr=False)
    user_id: UUID | None = None


class EntraLoginManager:
    def _cipher(self) -> Fernet:
        key = CredentialCipher().derive_key(b"mato-loop-entra-login-v1")
        return Fernet(base64.urlsafe_b64encode(key))

    def configuration(self, config: RuntimeConfig) -> tuple[str, str, str]:
        if not config.entra_configured:
            raise EntraAuthError("auth.externalLoginFailed")
        tenant = (config.entra_tenant_id or "").strip()
        client_id = (config.entra_client_id or "").strip()
        client_secret = (config.entra_client_secret or "").strip()
        try:
            tenant = str(UUID(tenant))
        except ValueError as exc:
            logger.error("Microsoft Entra tenant ID is not a UUID")
            raise EntraAuthError("auth.externalLoginFailed") from exc
        return tenant, client_id, client_secret

    async def start(
        self,
        config: RuntimeConfig,
        *,
        redirect_uri: str,
        return_to: str,
        user_id: UUID | None,
        session_hash: str | None = None,
    ) -> tuple[str, str]:
        tenant, client_id, _client_secret = self.configuration(config)
        verifier = secrets.token_urlsafe(64)
        attempt = EntraLogin(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            verifier=verifier,
            redirect_uri=redirect_uri,
            return_to=return_to,
            user_id=user_id,
            session_hash=session_hash,
        )
        cookie = self._cipher().encrypt(
            json.dumps(
                attempt.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
        ).decode("ascii")
        if len(cookie) > MAX_LOGIN_COOKIE_LENGTH:
            raise EntraAuthError
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        authorization_url = httpx.URL(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
            params={
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "response_mode": "query",
                "scope": "openid profile email",
                "state": attempt.state,
                "nonce": attempt.nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
            },
        )
        return str(authorization_url), cookie

    async def validate(self, state: str, cookie: str | None) -> EntraLogin:
        if not cookie or len(cookie) > MAX_LOGIN_COOKIE_LENGTH or not state.isascii():
            raise EntraAuthError
        try:
            payload = self._cipher().decrypt(cookie.encode("ascii"), ttl=LOGIN_TTL_SECONDS)
            attempt = EntraLogin.model_validate_json(payload)
        except (InvalidToken, UnicodeEncodeError, ValidationError) as exc:
            raise EntraAuthError from exc
        if not secrets.compare_digest(state, attempt.state):
            raise EntraAuthError
        return attempt

    async def exchange(
        self, config: RuntimeConfig, attempt: EntraLogin, code: str
    ) -> AuthenticatedIdentity:
        tenant, client_id, client_secret = self.configuration(config)
        try:
            async with httpx.AsyncClient(
                timeout=30, follow_redirects=False
            ) as client:
                response = await client.post(
                    f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": attempt.redirect_uri,
                        "code_verifier": attempt.verifier,
                        "scope": "openid profile email",
                    },
                )
                if response.status_code != 200:
                    raise EntraAuthError
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Microsoft Entra token exchange failed: %s", type(exc).__name__)
            raise EntraAuthError from exc
        token = payload.get("id_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise EntraAuthError
        return await asyncio.to_thread(self.identity_from_token, config, attempt, token)

    def identity_from_token(
        self, config: RuntimeConfig, attempt: EntraLogin, token: str
    ) -> AuthenticatedIdentity:
        tenant, client_id, _client_secret = self.configuration(config)
        jwks_url = f"https://login.microsoftonline.com/{tenant}/discovery/v2.0/keys"
        try:
            signing_key = jwt.PyJWKClient(jwks_url).get_signing_key_from_jwt(token)
            claims: dict[str, Any] = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=f"https://login.microsoftonline.com/{tenant}/v2.0",
                options={"require": ["exp", "iat", "nbf", "aud", "iss", "tid", "oid", "nonce"]},
            )
        except (jwt.PyJWTError, ValueError) as exc:
            logger.warning("Microsoft Entra ID token validation failed: %s", type(exc).__name__)
            raise EntraAuthError from exc
        claim_tenant = claims["tid"]
        if (
            not isinstance(claim_tenant, str)
            or claim_tenant.casefold() != tenant.casefold()
            or claims.get("nonce") != attempt.nonce
        ):
            raise EntraAuthError
        object_id = claims["oid"]
        if not isinstance(object_id, str) or not object_id:
            raise EntraAuthError
        username = (
            claims.get("preferred_username")
            or claims.get("email")
            or claims.get("name")
            or object_id
        )
        if not isinstance(username, str):
            raise EntraAuthError
        return AuthenticatedIdentity(
            subject=f"{claim_tenant}:{object_id}",
            username=username[:120],
        )

async def ensure_provider(
    db: AsyncSession, config: RuntimeConfig
) -> AuthenticationProvider:
    EntraLoginManager().configuration(config)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('mato-loop-entra-provider', 0))")
    )
    provider = await db.scalar(
        select(AuthenticationProvider).where(
            AuthenticationProvider.provider_type == PROVIDER_TYPE
        )
    )
    if provider is None:
        provider = AuthenticationProvider(provider_type=PROVIDER_TYPE)
        db.add(provider)
    provider.name = PROVIDER_NAME
    provider.enabled = True
    provider.auto_create_users = config.entra_auto_create_users
    provider.configuration = {
        "tenantId": (config.entra_tenant_id or "").strip(),
        "clientId": (config.entra_client_id or "").strip(),
    }
    await db.flush()
    return provider


entra_logins = EntraLoginManager()

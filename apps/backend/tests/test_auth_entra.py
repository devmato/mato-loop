import time
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.routes import auth
from mato_loop_backend.auth import AuthenticatedIdentity
from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.auth.entra import (
    LOGIN_TTL_SECONDS,
    EntraAuthError,
    EntraConfiguration,
    EntraLogin,
    EntraLoginManager,
)
from mato_loop_backend.config import RuntimeConfig
from mato_loop_backend.models import AuthenticationProvider, UserAccount

TENANT_ID = str(uuid4())
CLIENT_ID = str(uuid4())
PROVIDER_ID = uuid4()


@pytest.fixture
def login_cipher(tmp_path, monkeypatch):
    cipher = CredentialCipher(tmp_path / "credential.key")
    monkeypatch.setattr("mato_loop_backend.auth.entra.CredentialCipher", lambda: cipher)


def _config() -> EntraConfiguration:
    return EntraConfiguration(
        tenant_id=TENANT_ID,
        client_id=CLIENT_ID,
        client_secret="secret",
    )


async def test_entra_start_uses_authorization_code_and_pkce(login_cipher) -> None:
    manager = EntraLoginManager()

    authorization_url, cookie = await manager.start(
        _config(),
        provider_id=PROVIDER_ID,
        operation="login",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/chat",
        user_id=None,
    )

    query = parse_qs(urlparse(authorization_url).query)
    assert (await manager.validate(query["state"][0], cookie)).state == query["state"][0]
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert "code_challenge" in query
    assert "code_verifier" not in query


async def test_entra_state_survives_restart_and_rejects_invalid_cookie(
    login_cipher, monkeypatch
) -> None:
    manager = EntraLoginManager()
    url, cookie = await manager.start(
        _config(),
        provider_id=PROVIDER_ID,
        operation="login",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/",
        user_id=None,
    )
    state = parse_qs(urlparse(url).query)["state"][0]
    assert (await EntraLoginManager().validate(state, cookie)).state == state
    for bad_state, bad_cookie in [
        ("ä", cookie),
        ("different", cookie),
        (state, "different-browser"),
    ]:
        with pytest.raises(EntraAuthError):
            await manager.validate(bad_state, bad_cookie)
    now = time.time()
    monkeypatch.setattr("cryptography.fernet.time.time", lambda: now + LOGIN_TTL_SECONDS + 1)
    with pytest.raises(EntraAuthError):
        await manager.validate(state, cookie)


async def test_entra_login_attempts_do_not_exhaust_shared_capacity(login_cipher) -> None:
    manager = EntraLoginManager()
    for _ in range(65):
        url, cookie = await manager.start(
            _config(),
            provider_id=PROVIDER_ID,
            operation="login",
            redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
            return_to="/",
            user_id=None,
        )
    state = parse_qs(urlparse(url).query)["state"][0]
    assert (await manager.validate(state, cookie)).state == state


@pytest.mark.parametrize("issuer_valid", [True, False])
def test_entra_validates_signed_token_issuer(monkeypatch, issuer_valid: bool) -> None:
    manager = EntraLoginManager()
    attempt = EntraLogin(
        state="state",
        provider_id=PROVIDER_ID,
        configuration_tag="tag",
        nonce="nonce",
        verifier="verifier",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/",
    )
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "tid": TENANT_ID,
            "oid": "object-id",
            "nonce": "nonce",
            "aud": CLIENT_ID,
            "iss": f"https://login.microsoftonline.com/{TENANT_ID if issuer_valid else uuid4()}/v2.0",
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "test-key"},
    )
    key = type("SigningKey", (), {"key": private_key.public_key()})()
    client = type("Client", (), {"get_signing_key_from_jwt": lambda self, _: key})()
    monkeypatch.setattr("mato_loop_backend.auth.entra.jwt.PyJWKClient", lambda _: client)

    if issuer_valid:
        assert manager.identity_from_token(_config(), attempt, token).subject == f"{TENANT_ID}:object-id"
    else:
        with pytest.raises(EntraAuthError):
            manager.identity_from_token(_config(), attempt, token)


@pytest.mark.parametrize("path", ["//example.com", "/\\example.com", "/chat\nLocation: x"])
def test_entra_redirect_rejects_external_or_invalid_paths(path: str) -> None:
    assert auth._safe_return_to(path) == "/"


def test_entra_token_maps_verified_claims_to_opaque_subject(monkeypatch) -> None:
    manager = EntraLoginManager()
    attempt = EntraLogin(
        state="state",
        provider_id=PROVIDER_ID,
        configuration_tag="tag",
        nonce="expected-nonce",
        verifier="verifier",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/",
    )
    claims = {
        "tid": TENANT_ID,
        "oid": "object-id",
        "preferred_username": "person@example.com",
        "nonce": "expected-nonce",
    }

    class SigningKey:
        key = object()

    class JwkClient:
        def __init__(self, url: str) -> None:
            assert TENANT_ID in url

        def get_signing_key_from_jwt(self, token: str) -> SigningKey:
            assert token == "token"
            return SigningKey()

    def decode(_token, *_args, **kwargs):
        assert kwargs["audience"] == CLIENT_ID
        assert kwargs["issuer"] == (
            f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
        )
        return claims

    monkeypatch.setattr("mato_loop_backend.auth.entra.jwt.PyJWKClient", JwkClient)
    monkeypatch.setattr("mato_loop_backend.auth.entra.jwt.decode", decode)

    identity = manager.identity_from_token(_config(), attempt, "token")

    assert identity.subject == f"{TENANT_ID}:object-id"
    assert identity.username == "person@example.com"


def test_entra_token_rejects_wrong_nonce(monkeypatch) -> None:
    manager = EntraLoginManager()
    attempt = EntraLogin(
        state="state",
        provider_id=PROVIDER_ID,
        configuration_tag="tag",
        nonce="expected-nonce",
        verifier="verifier",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/",
    )
    monkeypatch.setattr(
        "mato_loop_backend.auth.entra.jwt.PyJWKClient",
        lambda _url: type(
            "Client",
            (),
            {"get_signing_key_from_jwt": lambda self, _token: type("Key", (), {"key": object()})()},
        )(),
    )
    monkeypatch.setattr(
        "mato_loop_backend.auth.entra.jwt.decode",
        lambda _token, *_args, **kwargs: {
            "tid": TENANT_ID,
            "oid": "object-id",
            "preferred_username": "person@example.com",
            "nonce": "wrong-nonce",
        },
    )

    with pytest.raises(EntraAuthError):
        manager.identity_from_token(_config(), attempt, "token")


@pytest.mark.parametrize("linking", [False, True])
async def test_callback_rejects_missing_initial_admin_or_revoked_link_session(
    monkeypatch, linking: bool
) -> None:
    attempt = EntraLogin(
        state="state",
        provider_id=PROVIDER_ID,
        configuration_tag="tag",
        operation="link" if linking else "login",
        nonce="nonce",
        verifier="verifier",
        redirect_uri="https://matoloop.example.com/api/auth/entra/callback",
        return_to="/",
        user_id=uuid4() if linking else None,
        session_hash="revoked" if linking else None,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = (
        [UserAccount(id=attempt.user_id, username="user", is_active=True), None]
        if linking else [0]
    )
    monkeypatch.setattr(auth.entra_logins, "validate", AsyncMock(return_value=attempt))
    monkeypatch.setattr(
        auth.entra_logins, "exchange",
        AsyncMock(return_value=AuthenticatedIdentity(subject="subject", username="user")),
    )
    provider = AuthenticationProvider(id=PROVIDER_ID, enabled=True)
    monkeypatch.setattr(auth, "provider_for_id", AsyncMock(return_value=provider))
    monkeypatch.setattr(auth, "provider_configuration", AsyncMock(return_value=_config()))
    monkeypatch.setattr(auth.entra_logins, "configuration_tag", lambda _: "tag")
    link = AsyncMock()
    resolve = AsyncMock()
    monkeypatch.setattr(auth, "link_external_identity", link)
    monkeypatch.setattr(auth, "resolve_external_identity", resolve)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})

    response = await auth.entra_callback(request, db, state="state", code="code", error=None)

    assert response.headers["location"] == (
        "/?authError=auth.externalLoginFailed"
        if linking else "/login?authError=auth.externalAccountUnavailable"
    )
    link.assert_not_awaited()
    resolve.assert_not_awaited()


@pytest.mark.parametrize("operation", ["login", "link", "test"])
async def test_callback_completes_login_or_link(
    login_cipher, monkeypatch, operation: str
) -> None:
    user = UserAccount(id=uuid4(), username="user", is_active=True, is_admin=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [1, user] if operation == "login" else [user, object()]
    monkeypatch.setattr(auth, "config", RuntimeConfig())
    monkeypatch.setattr(
        auth, "_entra_callback_uri",
        AsyncMock(return_value="https://matoloop.example.com/api/auth/entra/callback"),
    )
    monkeypatch.setattr(
        auth.entra_logins, "exchange",
        AsyncMock(return_value=AuthenticatedIdentity(subject="subject", username="user")),
    )
    provider = AuthenticationProvider(id=PROVIDER_ID, enabled=True)
    monkeypatch.setattr(auth, "provider_for_id", AsyncMock(return_value=provider))
    monkeypatch.setattr(auth, "provider_configuration", AsyncMock(return_value=_config()))
    link = AsyncMock()
    monkeypatch.setattr(auth, "link_external_identity", link)
    monkeypatch.setattr(auth, "resolve_external_identity", AsyncMock(return_value=user))
    create_session = AsyncMock(
        return_value=("session-token", datetime.now(UTC) + timedelta(days=1))
    )
    monkeypatch.setattr(
        auth, "create_login_session",
        create_session,
    )
    headers = (
        [(b"cookie", f"{auth.config.session_cookie_name}=existing-session".encode())]
        if operation != "login" else []
    )
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": headers})
    start = await auth._external_start(
        request, db, provider_id=PROVIDER_ID, operation=operation,
        return_to="/chat", user=user if operation != "login" else None,
    )
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    cookie = SimpleCookie()
    cookie.load(start.headers["set-cookie"])
    callback = Request({
        "type": "http", "method": "GET", "path": "/",
        "headers": [(b"cookie", f"{auth.LOGIN_COOKIE_NAME}={cookie[auth.LOGIN_COOKIE_NAME].value}".encode())],
    })

    response = await auth.entra_callback(callback, db, state=state, code="code", error=None)

    assert response.headers["location"] == {
        "login": "/chat",
        "link": "/?authLinked=1",
        "test": "/admin/login-providers?providerTest=success",
    }[operation]
    if operation == "link":
        link.assert_awaited_once()
    elif operation == "login":
        assert any(
            header.startswith(f"{auth.config.session_cookie_name}=session-token;")
            for header in response.headers.getlist("set-cookie")
        )
    else:
        link.assert_not_awaited()
        create_session.assert_not_awaited()
    db.commit.assert_awaited_once()


async def test_callback_rejects_configuration_changed_during_login(monkeypatch) -> None:
    attempt = EntraLogin(
        state="state", nonce="nonce", verifier="verifier", provider_id=PROVIDER_ID,
        configuration_tag="original", redirect_uri="https://example.com/callback",
        return_to="/",
    )
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(auth.entra_logins, "validate", AsyncMock(return_value=attempt))
    monkeypatch.setattr(
        auth.entra_logins, "exchange",
        AsyncMock(return_value=AuthenticatedIdentity(subject="subject", username="user")),
    )
    provider = AuthenticationProvider(id=PROVIDER_ID, enabled=True)
    monkeypatch.setattr(auth, "provider_for_id", AsyncMock(return_value=provider))
    monkeypatch.setattr(auth, "provider_configuration", AsyncMock(return_value=_config()))
    monkeypatch.setattr(
        auth.entra_logins, "configuration_tag", Mock(side_effect=["original", "changed"])
    )
    create_session = AsyncMock()
    monkeypatch.setattr(auth, "create_login_session", create_session)
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})

    response = await auth.entra_callback(request, db, state="state", code="code", error=None)

    assert response.headers["location"] == "/login?authError=auth.externalLoginFailed"
    create_session.assert_not_awaited()

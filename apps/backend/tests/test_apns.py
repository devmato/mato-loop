import base64
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from curl_cffi import CurlHttpVersion
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from mato_loop_backend import apns, notifications, push_content
from mato_loop_backend.api.errors import register_error_handlers
from mato_loop_backend.api.routes import notifications as routes
from mato_loop_backend.auth import credentials
from mato_loop_backend.auth.sessions import create_login_session, remove_login_session
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import (
    Credential,
    LoginSession,
    NativePushSubscription,
    Notification,
    UserAccount,
)
from mato_loop_backend.security import CredentialCipher
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.web_push import WebPushSessionTarget

_TOKEN = "01ab" * 16


@pytest.fixture
def configured(monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    monkeypatch.setattr(apns, "get_runtime_config", lambda: SimpleNamespace(secrets_dir=tmp_path))
    settings = {"enabled": True, "environment": "sandbox", "team_id": "A" * 10, "key_id": "B" * 10, "topic": "example.matoloop"}
    (tmp_path / "apns.json").write_text(json.dumps(settings))
    path = tmp_path / "apns.p8"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    path.chmod(0o600)
    return apns.load_apns_configuration()


def test_config_requires_private_key_and_signs_a_valid_provider_jwt(configured, tmp_path):
    assert configured.available
    key = configured.key
    token = apns._signed_provider_token(configured.settings, key)
    header, claims, signature = token.split(".")

    def decode(part):
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))

    assert json.loads(decode(header)) == {"alg": "ES256", "kid": "B" * 10}
    assert json.loads(decode(claims))["iss"] == "A" * 10
    raw = decode(signature)
    assert len(raw) == 64
    signature = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(signature, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert apns._signed_provider_token(configured.settings, key) == token
    (tmp_path / "apns.p8").chmod(0o644)
    assert not apns.load_apns_configuration().available


@pytest.mark.parametrize(("status", "body", "pruned"), [
    (200, {}, False), (400, {"reason": "BadDeviceToken"}, True),
    (410, {"reason": "Unregistered", "timestamp": 1000}, False),
    (410, {"reason": "Unregistered", "timestamp": 2000}, True),
    (403, {"reason": "InvalidProviderToken"}, False),
])
@pytest.mark.parametrize("environment", ["sandbox", "production"])
async def test_direct_transport_and_stale_token_cleanup(monkeypatch, tmp_path, configured, status, body, pruned, environment):
    cipher = CredentialCipher(tmp_path / "cipher.key")
    monkeypatch.setattr(apns, "CredentialCipher", lambda: cipher)
    subscription = NativePushSubscription(encrypted_token=cipher.encrypt({"token": _TOKEN}), registered_at=datetime.fromtimestamp(2, UTC))
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalar.return_value = subscription
    monkeypatch.setattr(apns, "AsyncSessionFactory", lambda: db)
    response = SimpleNamespace(status_code=status, http_version=CurlHttpVersion.V2_0, json=lambda: body)
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = response
    monkeypatch.setattr(apns, "CurlSession", constructor := MagicMock(return_value=client))
    delivery = apns.PreparedNativePush(uuid4(), configured.settings.model_copy(update={"environment": environment}), configured.key, (uuid4(),))
    session_id = uuid4()
    result = await apns.NativePushService.send(delivery, WebPushSessionTarget(type="session", sessionId=session_id), silent=True)
    host = "api.sandbox.push.apple.com" if environment == "sandbox" else "api.push.apple.com"
    assert client.post.call_args.args == (f"https://{host}/3/device/{_TOKEN}",)
    assert constructor.call_args.kwargs["allow_redirects"] is False
    assert constructor.call_args.kwargs["verify"] is True
    assert client.post.call_args.kwargs["json"] == {
        "aps": {"alert": {"title": "MatoLoop", "body": "Du hast eine neue Benachrichtigung."}},
        "subscriptionId": str(delivery.subscription_ids[0]),
        "target": {"type": "session", "sessionId": str(session_id)},
    }
    assert result == apns.NativePushResult(1, int(status == 200))
    assert db.commit.await_count == int(pruned)


@pytest.mark.parametrize("manual_test", [False, True])
async def test_focus_during_registration_lookup_blocks_only_automatic_push(monkeypatch, configured, manual_test):
    from mato_loop_backend.sessions.presence import mark_user_present

    delivery = apns.PreparedNativePush(uuid4(), configured.settings, configured.key, (uuid4(),))
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db

    async def lookup(_query):
        mark_user_present(delivery.user_id)
        return SimpleNamespace(encrypted_token=None)

    db.scalar.side_effect = lookup
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = SimpleNamespace(status_code=200, http_version=CurlHttpVersion.V2_0)
    monkeypatch.setattr(apns, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(apns, "CurlSession", MagicMock(return_value=client))
    monkeypatch.setattr(apns, "CredentialCipher", MagicMock(return_value=MagicMock(decrypt=lambda _: {"token": _TOKEN})))
    await apns.NativePushService.send(delivery, None, test=manual_test)
    assert client.post.await_count == int(manual_test)


async def test_native_delivery_uses_existing_batch_without_web_push(monkeypatch):
    user_id = uuid4()
    notice = Notification(id=uuid4(), user_id=user_id, session_id=uuid4(), kind="session.response")
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[notice]))
    delivery = object()
    monkeypatch.setattr(notifications, "AsyncSessionFactory", lambda: db)
    monkeypatch.setattr(notifications, "push_pause_remaining", lambda _: 0)
    monkeypatch.setattr(notifications.WebPushService, "prepare_delivery", AsyncMock(return_value=None))
    monkeypatch.setattr(apns.NativePushService, "prepare_delivery", AsyncMock(return_value=delivery))
    monkeypatch.setattr(apns.NativePushService, "send", send := AsyncMock())
    await notifications._send_pending_push(user_id, {notice.id: True})
    send.assert_awaited_once_with(delivery, WebPushSessionTarget(type="session", sessionId=notice.session_id),
                                  silent=True, notices={notice.id})


async def test_cookie_api_registration_replacement_rotation_and_logout(request, monkeypatch, tmp_path, configured):
    if not request.config.getoption("--native-push-db"):
        pytest.skip("requires migrated PostgreSQL; pass --native-push-db")
    config = get_runtime_config()
    engine = create_async_engine(config.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    cipher = CredentialCipher(tmp_path / "cipher.key")
    monkeypatch.setattr(apns, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(apns, "AsyncSessionFactory", factory)
    monkeypatch.setattr(credentials, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(routes, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(apns.StoredApnsSettings, "settings_key", f"apns-test-{uuid4()}")

    async def db_override():
        async with factory() as db:
            yield db

    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    register_error_handlers(app)
    app.dependency_overrides[get_db_session] = db_override
    base = "/api/notifications/native-push"
    users = [UserAccount(username=f"test-apns-{uuid4()}", is_admin=index == 0) for index in range(2)]

    try:
        async with factory() as db:
            db.add_all(users)
            await db.flush()
            logins = [(await create_login_session(db, user))[0] for user in users]
            await db.commit()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test.invalid") as client:
            payload = {"token": _TOKEN.upper(), "environment": "sandbox"}

            def use_login(index):
                client.cookies.set(config.session_cookie_name, logins[index])

            assert (await client.put(f"{base}/subscriptions", json=payload)).status_code == 401
            settings = configured.settings.model_dump()
            url = f"{base}/settings"

            async def save(key=None, **changes):
                files = {"file": ("AuthKey.p8", key)} if key is not None else None
                return await client.put(url, data={"settings": json.dumps({**settings, **changes})}, files=files)

            use_login(1)
            assert (await save()).status_code == 403
            use_login(0)
            assert (await client.get(f"{base}/status")).json()["source"] == "file"
            assert (await save()).status_code == 422
            assert (await save(team_id="invalid")).json()["error"]["code"] == "nativePush.invalidSettings"
            for bad_key in (b"invalid-input", b"x" * 4097, ec.generate_private_key(ec.SECP384R1()).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
            )):
                rejected = await save(bad_key)
                assert rejected.json()["error"]["code"] == "nativePush.invalidKey"
                assert bad_key.splitlines()[0] not in rejected.content
            pem = (tmp_path / "apns.p8").read_bytes()
            response = await save(pem, enabled=False)
            assert response.json()["source"] == "web" and not response.json()["enabled"]
            assert pem.splitlines()[1] not in response.content
            assert (await client.put(f"{base}/subscriptions", json=payload)).status_code == 503
            assert (await save()).json()["enabled"]
            assert (await save(key_id="C" * 10)).status_code == 422
            replacement = ec.generate_private_key(ec.SECP256R1())
            response = await save(replacement.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
            ), key_id="C" * 10)
            assert response.json()["keyId"] == "C" * 10
            assert (await save(b"bad-replacement")).status_code == 422
            bad = {**payload, "token": "01/another-endpoint"}
            response = await client.put(f"{base}/subscriptions", json=bad)
            assert response.status_code == 422 and bad["token"] not in response.text
            response = await client.put(f"{base}/subscriptions", json=payload)
            assert response.status_code == 204
            registration_id = UUID(response.headers["X-MatoLoop-Push-Subscription"])
            delivery = await apns.NativePushService.prepare_delivery(users[0].id)
            assert delivery.key.public_key() == replacement.public_key()
            repeated = None

            async def stale_rejection(*args, **kwargs):
                nonlocal repeated
                repeated = await client.put(f"{base}/subscriptions", json=payload)
                return SimpleNamespace(
                    status_code=400, http_version=CurlHttpVersion.V2_0, json=lambda: {"reason": "BadDeviceToken"},
                )

            await apns.NativePushService._deliver_one(
                SimpleNamespace(post=stale_rejection), delivery, registration_id, cipher, {}, {},
            )
            assert UUID(repeated.headers["X-MatoLoop-Push-Subscription"]) == registration_id
            preview = base64.b64encode(uuid4().bytes + uuid4().bytes).decode()
            registration = await client.put(f"{base}/subscriptions", json={
                **payload, "interactive": True, "previewKey": preview,
            })
            assert registration.status_code == 204 and registration.headers["X-MatoLoop-Push-Version"] == "1"
            async with factory() as db:
                device = await db.get(NativePushSubscription, registration_id)
                assert preview.encode() not in device.encrypted_token
                notice = Notification(user_id=users[0].id, title="Test", kind="agent.notice", deduplication_key=str(uuid4()))
                db.add(notice)
                await db.commit()
                snapshot = await push_content.notice_snapshot(db, users[0].id, {notice.id})
            state = {"subscription": str(registration_id), "refs": [str(notice.id)]}
            state_url, action_url = f"{base}/subscriptions/state", f"{base}/subscriptions/action"
            assert (await client.post(state_url, json=state)).json() == {"unread": 1, "active": state["refs"]}
            ticket = snapshot.ticket(cipher, registration_id, preview, int(datetime.now(UTC).timestamp()))
            action = {**state, "ticket": ticket, "action": "read"}
            use_login(1)
            assert (await client.post(action_url, json=action)).status_code == 409
            use_login(0)
            assert (await client.post(action_url, json=action)).status_code == 204
            assert (await client.post(action_url, json=action)).status_code == 409
            assert (await client.post(state_url, json=state)).json() == {"unread": 0, "active": []}
            result = await client.get(f"{base}/status")
            assert result.json()["registeredDevices"] == 1
            monkeypatch.setattr(apns.NativePushService, "send", send := AsyncMock(return_value=apns.NativePushResult(1, 1)))
            assert (await client.post(f"{base}/test")).json() == {"attempted": 1, "accepted": 1}
            assert send.call_args.args[0].user_id == users[0].id

            use_login(1)
            assert (await client.post(f"{base}/test")).status_code == 403
            response = await client.put(f"{base}/subscriptions", json=payload)
            assert response.status_code == 204
            assert UUID(response.headers["X-MatoLoop-Push-Subscription"]) != registration_id
            assert await apns.NativePushService.prepare_delivery(users[0].id, configured) is None
            use_login(0)
            assert (await client.request("DELETE", f"{base}/subscriptions", json=payload)).status_code == 204
            assert await apns.NativePushService.prepare_delivery(users[1].id, configured) is not None

            use_login(1)
            rotated = {**payload, "token": "03cd" * 16}
            assert (await client.put(f"{base}/subscriptions", json=rotated)).status_code == 204
            assert (await client.request("DELETE", f"{base}/subscriptions", json=payload)).status_code == 204
            async with factory() as db:
                rows = (await db.scalars(select(NativePushSubscription).join(LoginSession).where(LoginSession.user_id == users[1].id))).all()
                assert [cipher.decrypt(row.encrypted_token)["token"] for row in rows] == [rotated["token"]]
                login = await db.get(LoginSession, rows[0].login_session_id)
                login.expires_at = datetime.now(UTC) - timedelta(seconds=1)
                await db.commit()
            assert await apns.NativePushService.prepare_delivery(users[1].id, configured) is None
            async with factory() as db:
                await remove_login_session(db, logins[1])
                await db.commit()
                assert await db.get(NativePushSubscription, rows[0].id) is None
                stored = await SettingsStore.load_optional(db, apns.StoredApnsSettings)
                credential = await db.get(Credential, stored.credential_id)
                credential.encrypted_payload = b"damaged"
                await db.commit()
            use_login(0)
            status = (await client.get(f"{base}/status")).json()
            assert status["invalid"] and not status["configured"] and status["source"] == "web"
    finally:
        async with factory() as db:
            stored = await SettingsStore.load_optional(db, apns.StoredApnsSettings)
            if stored:
                await SettingsStore.delete(db, apns.StoredApnsSettings)
                await db.execute(delete(Credential).where(Credential.id == stored.credential_id))
            await db.execute(delete(UserAccount).where(UserAccount.id.in_([user.id for user in users])))
            await db.commit()
        await engine.dispose()

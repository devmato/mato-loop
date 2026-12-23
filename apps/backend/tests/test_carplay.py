from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import security
from mato_loop_backend.api import carplay_access
from mato_loop_backend.api.routes import carplay
from mato_loop_backend.models import ChatSession, Credential, LoginSession, UserAccount


@pytest.fixture
def car(monkeypatch, tmp_path, request):
    db = AsyncMock(spec=AsyncSession)
    now = datetime.now(UTC)
    user = UserAccount(id=uuid4(), is_active=True)
    login = LoginSession(id=uuid4(), user_id=user.id, scope="browser", expires_at=now + timedelta(hours=2))
    chat = ChatSession(id=uuid4(), user_id=user.id)
    rows = {(UserAccount, user.id): user, (LoginSession, login.id): login}

    def add(record):
        record.id, record.created_at = uuid4(), now
        rows[Credential, record.id] = record

    db.add.side_effect = add
    db.delete.side_effect = lambda record: rows.pop((Credential, record.id))
    db.get.side_effect = lambda model, key, **kw: rows.get((model, key))
    cipher = security.CredentialCipher(tmp_path / "key")
    monkeypatch.setattr(security, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(carplay, "ensure_personal_chat", AsyncMock(return_value=chat))
    settings = carplay_access.AssistantSettings(session_id=chat.id)
    monkeypatch.setattr(carplay_access.SettingsStore, "load", AsyncMock(return_value=settings))
    app = FastAPI()
    app.include_router(carplay.router)
    app.dependency_overrides[carplay.get_db_session] = lambda: db
    app.dependency_overrides[carplay.require_login_session] = lambda: login
    with TestClient(app, base_url="https://testserver/carplay/") as client:
        opt_in = getattr(request, "param", {})
        issued = client.post("access", json={"enabled": True, **opt_in})
        assert issued.status_code == 200 and "no-store" in issued.headers["cache-control"]
        assert issued.json()["expiresAt"] == int(login.expires_at.timestamp())
        assert issued.json()["navigation"] is opt_in.get("navigation", False)
        del app.dependency_overrides[carplay.require_login_session]
        client.headers["Authorization"] = "CarPlay " + issued.json()["token"]
        yield client, db, rows, user, login, settings


def test_scoped_grant_cannot_issue_access_and_requires_active_login(car):
    client, db, rows, user, login, settings = car
    assert client.post("access", json={"enabled": True}).status_code == 401
    original = client.headers["Authorization"]
    prefix, proof = original.split(".")
    client.headers["Authorization"] = prefix + "." + ("x" if proof[0] != "x" else "z") + proof[1:]
    assert client.delete("access").status_code == 401
    client.headers["Authorization"] = original
    user.is_active = False
    assert client.delete("access").status_code == 401
    user.is_active = True
    del rows[LoginSession, login.id]
    assert client.delete("access").status_code == 401
    rows[LoginSession, login.id] = login
    settings.session_id = uuid4()
    assert client.post("voice").status_code == 401
    assert client.delete("access").status_code == 204
    assert client.delete("access").status_code == 401


@pytest.mark.parametrize("car,navigation", [({}, False), ({"navigation": True}, True)], indirect=["car"])
async def test_voice_bound_to_issued_connection_and_revocable_grant(car, navigation, monkeypatch):
    client, db, _, user, _, settings = car
    chat_id, connection_id = settings.session_id, uuid4()
    live = SimpleNamespace(session_id=chat_id, user_id=user.id, carplay=False, browser_attached=False)
    start = AsyncMock(return_value={"connectionId": str(connection_id), "transport": "pcm"})
    monkeypatch.setattr(carplay.voice_coordinator, "start", start)
    monkeypatch.setattr(carplay.voice_coordinator, "live", {connection_id: live})
    db.__aenter__.return_value = db
    monkeypatch.setattr(carplay_access, "AsyncSessionFactory", lambda: db)
    headers = [(b"authorization", client.headers["Authorization"].encode()),
               (b"host", b"testserver"), (b"origin", b"https://testserver")]
    socket = WebSocket({"type": "websocket", "headers": headers}, AsyncMock(), AsyncMock())
    assert client.post("voice", json={"sessionId": str(uuid4())}).status_code == 422
    assert client.post("voice", json={"navigation": True}).status_code == 422
    assert client.post("voice").json() == {
        "sessionId": str(chat_id), "connectionId": str(connection_id), "transport": "pcm",
    }
    start.assert_awaited_once_with(db, chat_id, user.id, None, None)
    assert live.carplay and live.carplay_navigation is navigation
    assert await carplay_access.voice_login(socket, chat_id, connection_id) == user.id
    foreign_headers = [*headers[:-1], (b"origin", b"https://other.invalid")]
    foreign = WebSocket({"type": "websocket", "headers": foreign_headers}, AsyncMock(), AsyncMock())
    assert await carplay_access.voice_login(foreign, chat_id, connection_id) is None
    assert await carplay_access.voice_login(socket, uuid4(), connection_id) is None
    other = uuid4()
    carplay.voice_coordinator.live[other] = live
    assert await carplay_access.voice_login(socket, chat_id, other) is None
    target = ChatSession(id=uuid4(), user_id=user.id)
    monkeypatch.setattr(carplay_access, "owned_chat", AsyncMock(return_value=target))
    live.session_id = target.id
    assert await carplay_access.voice_login(socket, chat_id, connection_id) is None
    live.browser_attached = True
    assert await carplay_access.voice_login(socket, chat_id, connection_id) == (user.id if navigation else None)
    if navigation:
        carplay_access.owned_chat.assert_awaited_once_with(db, target.id, user.id)
        target.user_id = uuid4()
        assert await carplay_access.voice_login(socket, chat_id, connection_id) is None
        target.user_id = user.id
    else:
        live.session_id = chat_id
    assert client.delete("access").status_code == 204
    assert await carplay_access.voice_login(socket, chat_id, connection_id) is None

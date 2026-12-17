from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import security
from mato_loop_backend.api.routes import carplay
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    Credential,
    LoginSession,
    Message,
    UserAccount,
)


@pytest.fixture
def car(monkeypatch, tmp_path):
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
    monkeypatch.setattr(carplay, "get_owned_session", AsyncMock(return_value=chat))
    settings = carplay.AssistantSettings(session_id=chat.id)
    monkeypatch.setattr(carplay.SettingsStore, "load", AsyncMock(return_value=settings))
    app = FastAPI()
    app.include_router(carplay.router)
    app.dependency_overrides[carplay.get_db_session] = lambda: db
    app.dependency_overrides[carplay.require_login_session] = lambda: login
    with TestClient(app, base_url="https://testserver/carplay/") as client:
        issued = client.post("access", json={"enabled": True})
        assert issued.status_code == 200 and "no-store" in issued.headers["cache-control"]
        assert issued.json()["expiresAt"] == int(login.expires_at.timestamp())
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
    assert client.post("turns", json={"content": "Hallo"}).status_code == 401
    assert client.delete("access").status_code == 204
    assert client.delete("access").status_code == 401


def test_only_personal_turn_final_answer_without_approvals(car, monkeypatch):
    client, db, rows, user, login, settings = car
    send = AsyncMock()
    monkeypatch.setattr(carplay.session_service, "send_message", send)
    assert client.post("turns", json={"content": "Hallo", "run_id": str(uuid4())}).status_code == 422
    assert client.post("turns", json={"content": "  /assistant-init"}).status_code == 422
    send.assert_not_awaited()
    accepted = client.post("turns", json={"content": "Hallo"})
    run_id = UUID(accepted.json()["runId"])
    send.assert_awaited_once()
    assert send.await_args.args == (settings.session_id, carplay.SendMessageRequest(
        content="Hallo", run_id=run_id,
    ), user, db)
    run = AgentRun(id=run_id, session_id=settings.session_id, status="waiting_approval",
                   created_at=datetime.now(UTC), result_message_id=uuid4())
    rows[AgentRun, run_id] = run
    message = Message(id=run.result_message_id, session_id=run.session_id, role="assistant",
                      generation_status="completed", provider_data={}, content="Guten Tag!")
    rows[Message, message.id] = message
    path = f"turns/{run_id}"
    assert client.get(f"turns/{uuid4()}").status_code == 404
    assert client.get(path).json() == {"status": "approval"}
    run.status = "completed"
    db.scalar.return_value = True
    assert client.get(path).json() == {"status": "unspoken"}
    db.scalar.return_value = False
    assert client.get(path).json() == {"status": "answer", "answer": message.content}
    run.created_at -= timedelta(minutes=3)
    assert client.get(path).status_code == 404

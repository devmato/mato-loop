import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from mato_loop_backend.api.errors import register_error_handlers
from mato_loop_backend.api.routes import ios_share
from mato_loop_backend.auth.sessions import create_login_session, remove_login_session
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project, UserAccount


@pytest.mark.parametrize("target", ["new", "personal", "session"])
async def test_share_dispatches_to_chosen_chat_only(monkeypatch, target):
    user, session_id, project_id, run_id = UserAccount(id=uuid4()), uuid4(), uuid4(), uuid4()
    db = AsyncMock()
    create = AsyncMock(return_value={"session": {"id": str(session_id), "projectId": str(project_id)}})
    send = AsyncMock()
    monkeypatch.setattr(ios_share.sessions, "_duplicate_submission_response", AsyncMock(return_value=None))
    monkeypatch.setattr(ios_share.sessions, "_create_session", create)
    monkeypatch.setattr(ios_share.sessions, "_send_message", send)
    monkeypatch.setattr(ios_share, "ensure_personal_chat", AsyncMock(return_value=ChatSession(id=session_id)))
    payload = {"target": target, "runId": str(run_id), "sharedText": "/example"}
    if target == "new":
        payload["projectId"] = str(project_id)
    if target == "session":
        payload["sessionId"] = str(session_id)
    receipt = await ios_share.send(user, db, json.dumps(payload))
    assert (receipt.sessionId, receipt.runId) == (session_id, run_id)
    if target == "new":
        request = create.await_args.args[0]
        assert request.project_id == project_id
    else:
        assert send.await_args.args[0] == session_id
        request = send.await_args.args[1]
    assert request.run_id == run_id and request.content.endswith("\n> /example")


async def test_share_grant_targets_retry_and_logout(request, tmp_path, monkeypatch):
    if not request.config.getoption("--native-push-db"):
        pytest.skip("requires migrated iOS test database")
    config = get_runtime_config()
    engine = create_async_engine(config.database_url, poolclass=NullPool)
    cipher = ios_share.CredentialCipher(tmp_path / "share.key")
    monkeypatch.setattr(ios_share, "CredentialCipher", lambda: cipher)
    app = FastAPI()
    app.include_router(ios_share.router, prefix="/api")
    register_error_handlers(app)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            factory = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")

            async def database():
                async with factory() as db:
                    yield db

            app.dependency_overrides[get_db_session] = database
            async with factory() as db:
                user, other = (UserAccount(username=str(uuid4())) for _ in range(2))
                db.add_all([user, other])
                await db.flush()
                login, _ = await create_login_session(db, user)
                project = Project(name="Testprojekt", user_id=user.id)
                db.add(project)
                await db.flush()
                chat = ChatSession(title="Dokument", user_id=user.id, project_id=project.id)
                db.add_all([chat, ChatSession(title="Testprojekt", user_id=other.id)])
                await db.flush()
                message = Message(role="user", session_id=chat.id, content="Test")
                db.add(message)
                await db.flush()
                run = AgentRun(session_id=chat.id, input_message_id=message.id, status="completed")
                db.add(run)
                await db.commit()
            async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test.invalid/api/ios-share/") as client:
                client.cookies.set(config.session_cookie_name, login)
                assert (await client.get("targets")).status_code == 401
                access = await client.post("access", json={})
                client.cookies.clear()
                client.headers["Authorization"] = "MatoShare " + access.json()["token"]
                result = await client.get("targets", params={"q": "Testprojekt"})
                assert result.json()["sessions"] == [{"id": str(chat.id), "title": chat.title, "projectName": project.name}]
                payload = {"target": "session", "sessionId": str(chat.id), "runId": str(run.id), "sharedText": "Test"}
                receipt = await client.post("send", files={"payload": (None, json.dumps(payload))})
                assert receipt.json() == {"sessionId": str(chat.id), "runId": str(run.id)}
                send = AsyncMock()
                monkeypatch.setattr(ios_share.sessions, "_send_message", send)
                payload = {"target": "session", "sessionId": str(chat.id), "runId": str(uuid4())}
                response = await client.post("send", data={"payload": json.dumps(payload)},
                                             files={"files": ("test.txt", b"example", "text/plain")})
                assert response.status_code == 202 and len(send.await_args.args[4]) == 1
                async with factory() as db:
                    await remove_login_session(db, login)
                    await db.commit()
                assert (await client.get("targets")).status_code == 401
    finally:
        await engine.dispose()

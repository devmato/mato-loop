import base64
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import apns, push_content
from mato_loop_backend.agent.run_support import _argument_edit_payload
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import approvals, questions
from mato_loop_backend.api.routes import notifications as routes
from mato_loop_backend.execution import ShellInspectResult
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    ExecutionAgent,
    Notification,
    QuestionRequest,
)
from mato_loop_backend.permissions.policy import shell_command_permissions
from mato_loop_backend.permissions.requests import request_approval
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.security import CredentialCipher
from mato_loop_backend.tools.computer import SHELL_RUN


@pytest.fixture
def chat():
    return ChatSession(id=uuid4(), user_id=uuid4(), session_type="chat", title="Vertraulich")


@pytest.fixture
def question(chat):
    return QuestionRequest(id=uuid4(), session_id=chat.id, run_id=uuid4(), status="pending", questions=[{
        "id": "publish", "type": "single_choice", "question": "Mit Anhang?",
        "options": [{"label": "Nein"}, {"label": "Ja"}],
    }])


def test_preview_key_must_be_aes256():
    with pytest.raises(ValidationError):
        apns.NativePushSubscriptionInput(token="ab" * 32, environment="sandbox", previewKey="A" * 44)


async def test_only_latest_answer_can_be_replied_to_and_only_owner_device_sees_preview(chat, tmp_path):
    message = SimpleNamespace(id=uuid4(), role="assistant", generation_status="completed", error_code=None)
    notice = Notification(id=uuid4(), title=chat.title, session_id=chat.id, kind="session.response",
                          deduplication_key=f"message:{message.id}", body="**Fertig**\n```python\nprivate_code()\n```")
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = [notice]
    db.scalar.return_value = chat
    db.execute.return_value = MagicMock(first=MagicMock(return_value=message))
    snapshot = await push_content.notice_snapshot(db, chat.user_id, {notice.id})
    cipher = CredentialCipher(tmp_path / "test.key")
    device = uuid4()
    payload = apns._payload(subscription_id=device, silent=False, test=False)
    snapshot.enrich(payload, cipher, None, 2)
    thread = payload["aps"]["thread-id"]
    other = apns._payload(subscription_id=uuid4(), silent=False, test=False)
    snapshot.enrich(other, cipher, None, 2)
    assert other["aps"]["thread-id"] != thread and payload["aps"]["badge"] == 2
    assert "sealed" not in payload and "category" not in payload["aps"]
    raw = AESGCM.generate_key(256)
    key = base64.b64encode(raw).decode()
    target = {"type": "session", "sessionId": str(chat.id)}
    snapshot.enrich(payload, cipher, key, 2, target=target)
    wire = json.dumps(payload)
    assert payload["aps"]["thread-id"] == thread and str(chat.id) not in wire and str(notice.id) not in wire
    assert len(wire) <= 4096 and not any(word in wire for word in ("Vertraulich", "Fertig", "private_code", key))
    sealed = base64.b64decode(payload["sealed"])
    decoded = json.loads(AESGCM(raw).decrypt(sealed[:12], sealed[12:], f"MatoLoop.push.v1:{device}".encode()))
    assert decoded["category"] == "ML_MESSAGE" and decoded["body"] == "Fertig"
    assert decoded["target"] == target and decoded["refs"] == [str(notice.id)]
    ticket = decoded["action"]
    assert snapshot.accepts(cipher, device, key, "reply", ticket)
    assert not snapshot.accepts(cipher, uuid4(), key, "reply", ticket)
    assert not snapshot.accepts(cipher, device, key, "allow_once", ticket)
    message.id = uuid4()
    changed = await push_content.notice_snapshot(db, chat.user_id, {notice.id})
    assert not changed.accepts(cipher, device, key, "reply", ticket)


@pytest.mark.parametrize("kind", ["password", "value", "tbs_customer", "multiple_choice", "multi", "many", "oversized"])
def test_open_only_question_retains_private_target(question, chat, kind, tmp_path):
    q = question.questions[0]
    if kind == "multi":
        question.questions *= 2
    elif kind == "many":
        q["options"].extend([{"label": "Später"}, {"label": "Nie"}])
    elif kind == "tbs_customer":
        q["id"] = kind
    elif kind != "oversized":
        q["type"] = kind
    snapshot = push_content._question(question, chat)
    target = {"type": "session", "sessionId": str(chat.id), "questionId": str(question.id)}
    if kind == "oversized":
        snapshot = replace(snapshot, body="📦" * 2000)
    else:
        preview = snapshot.desktop_payload(uuid4(), None)["notification"]
        assert preview["target"] == target and "ticket" not in preview
        assert (q["question"] in preview["body"]) == (kind in {"multi", "multiple_choice", "many"})
    device, raw = uuid4(), AESGCM.generate_key(256)
    payload = apns._payload(subscription_id=device, silent=False, test=False)
    snapshot.enrich(payload, CredentialCipher(tmp_path / "test.key"), base64.b64encode(raw).decode(), 1)
    sealed = base64.b64decode(payload["sealed"])
    decoded = json.loads(AESGCM(raw).decrypt(sealed[:12], sealed[12:], f"MatoLoop.push.v1:{device}".encode()))
    assert decoded["target"] == target and not decoded["category"] and "action" not in decoded
    assert len(json.dumps(payload)) <= 4096 and str(question.id) not in json.dumps(payload)


@pytest.mark.parametrize("action,label", [("yes", "Ja"), ("option2", "Morgen")])
async def test_direct_answer_revalidates_current_question_and_uses_original_option_label(
    chat, question, monkeypatch, tmp_path, action, label,
):
    if action == "option2":
        question.questions[0].update(question="Wann?", options=[{"label": "Heute"}, {"label": label}])
    else:
        question.questions[0].update(question="Mit Anhang?\n" + "a" * 500)
        question.questions[0]["options"][1]["description"] = "Auch löschen"
    db = AsyncMock(spec=AsyncSession)
    cipher = CredentialCipher(tmp_path / "test.key")
    key = base64.b64encode(AESGCM.generate_key(256)).decode()
    device = SimpleNamespace(id=uuid4(), topic="test", environment="sandbox", encrypted_token=cipher.encrypt({"previewKey": key}))
    monkeypatch.setattr(routes, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(routes, "_push_device", AsyncMock(return_value=device))
    monkeypatch.setattr(routes, "effective_apns_configuration", AsyncMock(return_value=SimpleNamespace(available=True, settings=device)))
    monkeypatch.setattr(questions, "answer_question", resolve := AsyncMock())
    db.scalars.return_value = [question.id]
    db.scalar.side_effect = [chat, chat, None, chat]
    db.get.side_effect = lambda cls, *_args, **_kwargs: question if cls is QuestionRequest else None
    snapshot = await push_content.request_snapshot(db, chat.user_id, {question.id})
    now = int(push_content.time.time())
    payload = routes.PushAction(subscription=device.id, refs={question.id}, action=action,
                                ticket=snapshot.ticket(cipher, device.id, key, now))
    assert not snapshot.accepts(cipher, device.id, key, action, snapshot.ticket(cipher, device.id, key, now - 901))
    if action == "option2":
        assert snapshot.body == "Wann?\n1. Heute\n2. Morgen"
        assert not snapshot.accepts(cipher, device.id, key, "option3", payload.ticket.get_secret_value())
    else:
        assert snapshot.body.endswith("…\nNein\nJa: Auch löschen")
    user = SimpleNamespace(id=chat.user_id)
    await routes.push_action(payload, None, user, db)
    assert resolve.await_args.args[0] == question.id
    assert resolve.await_args.args[1].answers == {"publish": [label]}
    if action == "option2":
        question.questions[0]["options"].reverse()
    else:
        question.questions[0]["question"] += "Andere Frage?"
    with pytest.raises(ApiError):
        await routes.push_action(payload, None, user, db)
    assert resolve.await_count == 1
    question.questions[0]["type"] = "free_text"
    assert push_content._question(question, chat).category == "ML_QUESTION"


@pytest.mark.parametrize("action", ["allow_session", "approve", "allow_once"])
async def test_native_decision_matches_the_original_request(chat, monkeypatch, tmp_path, action):
    db = AsyncMock(spec=AsyncSession)
    cipher = CredentialCipher(tmp_path / "test.key")
    monkeypatch.setattr(push_content, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(routes, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(approvals, "decide_approval", decide := AsyncMock())
    draft = "a" * 64 if action == "allow_once" else None
    approval = ApprovalRequest(
        id=uuid4(), user_id=chat.user_id, session_id=chat.id, status="pending", title="Prüfen", summary="Details",
        run_id=None if action == "approve" else uuid4(), available_decisions=[action, "deny"],
        request_type="memory_change" if action == "approve" else "agent_action",
        action_kind="build_skill" if draft else "memory_update" if action == "approve" else "read",
        payload={"draftFile": {"initialRevision": draft}} if draft else {},
    )
    db.get.return_value = approval
    db.scalars.return_value = [approval.id]
    db.scalar.side_effect = [chat, chat, None]
    login = SimpleNamespace(id=uuid4(), user_id=chat.user_id)
    snapshot = await push_content.request_snapshot(db, chat.user_id, {approval.id})
    preview = snapshot.desktop_payload(login.id, uuid4())["notification"]
    assert preview["target"] == {"type": "session", "sessionId": str(chat.id), "approvalId": str(approval.id)}
    assert push_content.ACTIONS[preview["category"]] == {action, "deny"}
    args = routes.NotificationAction(refs={approval.id}, action=action, ticket=preview["ticket"])
    await routes.desktop_action(args, login, SimpleNamespace(id=chat.user_id), db)
    assert decide.await_args.args[1] == approvals.ApprovalDecisionRequest(decision=action, expected_revision=draft)


@pytest.mark.parametrize("desktop", [False, True])
async def test_native_session_decision_reuses_chat_handler_and_binds_the_exact_scope(chat, monkeypatch, tmp_path, desktop):
    db = AsyncMock(spec=AsyncSession)
    cipher = CredentialCipher(tmp_path / "test.key")
    key = base64.b64encode(AESGCM.generate_key(256)).decode()
    device = SimpleNamespace(id=uuid4(), topic="test", environment="sandbox", encrypted_token=cipher.encrypt({"previewKey": key}))
    monkeypatch.setattr(routes, "CredentialCipher", lambda: cipher)
    monkeypatch.setattr(routes, "_push_device", AsyncMock(return_value=device))
    monkeypatch.setattr(routes, "effective_apns_configuration", AsyncMock(return_value=SimpleNamespace(available=True, settings=device)))
    resolve = AsyncMock()
    monkeypatch.setattr(approvals, "decide_approval", resolve)
    command = "mkdir results"
    agent = ExecutionAgent(id=uuid4(), user_id=chat.user_id, alias="Workstation")
    request, = shell_command_permissions(agent.id, "/work", command, ShellInspectResult(
        required_categories=["write"], targets=[], analysis_complete=True, classification="write",
        commands=[], inspection_revision="a" * 64,
    ))
    call = ToolCall(id="call", name="shell_run", arguments={"command": command})
    capture = AsyncMock(spec=AsyncSession)
    capture.get.return_value = agent
    capture.add.side_effect = InterruptedError
    run = AgentRun(id=uuid4(), session_id=chat.id, trust_level="private")
    with pytest.raises(InterruptedError):
        await request_approval(SimpleNamespace(_pending_continuations={}), capture, run, chat, call, request,
                               argument_edit=_argument_edit_payload(SHELL_RUN, call.arguments))
    approval = capture.add.call_args.args[0]
    approval.id, approval.status = uuid4(), "pending"
    for item in approval.payload["displayItems"]:
        item["label"] = "Translated field"
    approval.payload["displayItems"].reverse()
    db.scalars.return_value = [approval.id]
    db.get.return_value = approval
    db.scalar.side_effect = lambda stmt: chat if "chat_sessions.id" in str(stmt) else None
    snapshot = await push_content.request_snapshot(db, chat.user_id, {approval.id})
    assert snapshot.category == "ML_APPROVAL_SESSION" and f"Shell-Befehl ausführen: {command} · Arbeitsverzeichnis: /work" in snapshot.body
    assert "Computer: Workstation" in snapshot.body
    user = SimpleNamespace(id=chat.user_id)
    login = SimpleNamespace(id=uuid4(), user_id=user.id)
    if desktop:
        monkeypatch.setattr(push_content, "CredentialCipher", lambda: cipher)
        preview = snapshot.desktop_payload(login.id, uuid4())["notification"]
        args = routes.NotificationAction(refs={preview["ref"]}, action="allow_session", ticket=preview["ticket"])
        submit = routes.desktop_action
        with pytest.raises(ApiError):
            await submit(args, SimpleNamespace(id=uuid4(), user_id=user.id), user, db)
    else:
        args = routes.PushAction(subscription=device.id, refs={approval.id}, action="allow_session",
                                 ticket=snapshot.ticket(cipher, device.id, key, int(push_content.time.time())))
        submit = routes.push_action
    await submit(args, login, user, db)
    assert resolve.await_args.args[1] == approvals.ApprovalDecisionRequest(decision="allow_session")
    if desktop:
        approval.payload["sessionGrants"][0]["resourceType"] = "shell_computer"
    else:
        approval.payload["arguments"]["command"] = "mkdir other"
        next(i for i in approval.payload["displayItems"] if i["role"] == "command")["value"] = "mkdir other"
        assert "mkdir other" not in (await push_content.request_snapshot(db, chat.user_id, {approval.id})).body
    with pytest.raises(ApiError):
        await submit(args, login, user, db)
    assert resolve.await_count == 1

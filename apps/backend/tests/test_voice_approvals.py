from contextlib import nullcontext
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from mato_loop_backend.agent.run_support import _run_action_scope
from mato_loop_backend.messaging.approvals import build_approval_payload
from mato_loop_backend.messaging.teams_cards import interaction_card
from mato_loop_backend.models import AgentRun, ApprovalRequest, ChatSession, MessagingOutbox
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.sessions import service as sessions
from mato_loop_backend.tools import access, session_handoff
from mato_loop_backend.voice import internal, service
from mato_loop_backend.voice.approvals import (
    SpokenApproval,
    voice_approval_prompt,
)


async def _handoff(monkeypatch, brief="Plane den nächsten Schritt.", *, public=False, mode="start"):
    source = ChatSession(id=uuid4(), user_id=uuid4(), trust_level="private")
    run = AgentRun(id=uuid4(), session_id=source.id, trust_level="private")
    target = ChatSession(id=uuid4(), title="Planung", trust_level="public" if public else "private")
    args = session_handoff.SessionHandoffArguments(
        session_id=target.id if mode == "start" else None, title=None if mode == "start" else target.title,
        mode=mode, brief=None if mode == "create" else brief,
    )
    call = ToolCall("test", "session_handoff", args.model_dump(mode="json"))
    context = SimpleNamespace(session=source, db=AsyncMock(), tool_call=call)
    if mode == "implement":
        target.agent_profile_id = uuid4()
        monkeypatch.setattr(sessions, "prepare_new_session", AsyncMock(return_value=(target, None, None, "local")))
        monkeypatch.setattr(sessions, "resolve_new_handoff_model", Mock(return_value=(["private"], "Lokal")))
    monkeypatch.setattr(session_handoff, "_existing_target", AsyncMock(return_value=target))
    monkeypatch.setattr(session_handoff, "_target_model", AsyncMock(return_value=(["private"], "Lokal")))
    monkeypatch.setattr(session_handoff, "handoff_grant_binding", AsyncMock(return_value=()))
    allow = AsyncMock(return_value=False)
    monkeypatch.setattr(access, "allow", allow)
    await session_handoff._apply_handoff(args, context, run)
    request = allow.await_args.args[1]
    return ApprovalRequest(
        id=uuid4(), user_id=source.user_id, session_id=source.id, run_id=run.id, status="pending",
        request_type="agent_action", action_kind=request.action_kind, capability=request.capability,
        resource_type=request.resource_type, resource_scope=request.resource_scope, risk_level=request.risk_level,
        title=request.title, summary=request.summary, available_decisions=list(request.available_decisions),
        payload={
            "tool": call.name, "arguments": call.arguments, "toolCallId": call.id, "trustLevel": run.trust_level,
            "runActionScope": _run_action_scope(request, call), "runActionOnly": True,
            "sensitiveAccess": request.sensitive_access, "resourceDisplay": request.resource_display,
            "displayItems": [asdict(item) | {"value": list(item.value) if item.format == "list" else item.value}
                             for item in request.display_items], **request.approval_details,
        },
    )


def test_spoken_access_names_origin_operation_and_computer_without_rewriting_details():
    request = ApprovalRequest(
        request_type='agent_action', status='pending', action_kind='edit_file', capability='filesystem.write',
        resource_type='execution_directory', resource_scope='scope', title='Datei bearbeiten erlauben?',
        summary='Der Agent möchte /docs/Plan.md verwenden.', reason='Ich möchte den Termin ergänzen.',
        available_decisions=['allow_once', 'allow_session', 'deny'],
        payload={'runActionScope': 'a' * 64, 'sensitiveAccess': False, 'resourceDisplay': '/docs/Plan.md',
                 'displayItems': [{'label': 'Computer', 'value': 'Büro'}, {'label': 'Zeile', 'value': '12'}]},
    )
    assert voice_approval_prompt(request, session_title='Planung') == (
        'Session: Planung; Umfang: einmalig; Aktion: Datei bearbeiten; Zugriff: /docs/Plan.md; '
        'Computer: Büro; Zeile: 12; Grund: Ich möchte den Termin ergänzen.'
    )
    assert voice_approval_prompt(request, session_title='Mein Passwort') is None


def test_memory_prompt_speaks_actual_content_not_session_grant_metadata():
    request = ApprovalRequest(
        id=uuid4(), session_id=uuid4(), run_id=uuid4(),
        request_type='agent_action', status='pending', action_kind='memory_write', capability='memory.write',
        resource_type='session', resource_scope=str(uuid4()), title='Memory speichern?',
        summary='Der Agent möchte ein neues Memory speichern.', reason='Damit ich deine Getränkeauswahl kenne.',
        available_decisions=['allow_once', 'allow_session', 'deny'],
        payload={'runActionScope': 'a' * 64, 'sensitiveAccess': False, 'resourceDisplay': 'Aktuelle Session',
                 'displayItems': [{'label': 'Freigegebener Bereich', 'value': ['Aktuelle Session']}],
                 'arguments': {'action': 'create', 'content': 'Du trinkst lieber Tee.'}},
    )
    prompt = voice_approval_prompt(request)
    assert prompt == 'Umfang: einmalig; Aktion: Für künftige Gespräche merken; Inhalt: „Du trinkst lieber Tee.“'
    assert '„Du trinkst lieber Tee.“' in build_approval_payload(request).text
    request.payload['arguments']['pin'] = True
    assert 'Für künftige Gespräche merken und immer berücksichtigen' in voice_approval_prompt(request)
    request.payload['arguments']['content'] = 'Deine Zugangsdaten sind privat.'
    assert voice_approval_prompt(request) is None
    payload = build_approval_payload(request)
    assert 'Zugangsdaten' not in payload.text and [a.decision for a in payload.actions] == ['deny']


async def test_handoff_approval_first_prompt_and_cards_show_the_exact_destination_and_complete_brief(monkeypatch):
    brief = "Untersuche das Problem. " * 11 + "Nichts ändern."
    approval = await _handoff(monkeypatch, brief)
    payload = build_approval_payload(approval)
    assert [action.decision for action in payload.actions] == ["allow_once", "deny"]
    prompt = voice_approval_prompt(approval)
    assert prompt == (
        'Umfang: einmalig; Ziel-Session: Planung; Projekt: Ohne Projekt; Aktion: Auftrag starten; '
        f'Zielmodell: Lokal; Übergabetext: „{brief}“'
    )
    assert approval.payload['arguments']['session_id'] not in prompt
    assert all(field in payload.text for field in (
        "Planung", approval.payload["arguments"]["session_id"], "Dort weiterarbeiten", "Zielmodell: Lokal", brief,
    ))
    card = interaction_card(MessagingOutbox(id=uuid4(), payload=payload.model_dump(mode="json", by_alias=True)))
    assert "\n".join(block["inlines"][0]["text"] for block in card["body"][1:]) == payload.text
    binding = SpokenApproval.for_request(uuid4(), approval)
    next(item for item in approval.payload["displayItems"] if item["label"] == "Zielmodell")["value"] = "Anderes"
    assert binding != SpokenApproval.for_request(binding.task_id, approval)
    assert voice_approval_prompt(approval) is None


@pytest.mark.parametrize("mode,action", [("create", "Nur anlegen"), ("note", "Nur ablegen"), ("implement", "Umsetzung starten")])
async def test_new_session_approval_distinguishes_creating_saving_and_starting(monkeypatch, mode, action):
    approval = await _handoff(monkeypatch, mode=mode)
    card = build_approval_payload(approval).text
    assert 'Neue Session: Planung' in card and f'Aktion: {action}' in card
    prompt = voice_approval_prompt(approval)
    assert 'Umfang: einmalig; Neue Session: Planung; Projekt: Ohne Projekt' in prompt
    assert f"Aktion: {'Nur als Notiz ablegen' if mode == 'note' else action}" in prompt
    for text in (prompt, card):
        assert ('Plane den nächsten Schritt.' in text) == (mode != 'create')
        assert ('Anderes Profil' in text and 'Lokal' in text) == (mode == 'implement')


@pytest.mark.parametrize("case", ["public", "protected", "long", "scope", "missing_model", "draft", "action"])
async def test_invalid_or_sensitive_handoff_approval_is_never_offered_or_disclosed(monkeypatch, case):
    brief = "Nur zur Prüfung" + {"protected": " mit Zugangsdaten", "long": "a" * 3600}.get(case, "")
    approval = await _handoff(monkeypatch, brief, public=case == "public")
    if case == "scope":
        approval.payload["runActionScope"] = "a" * 64
    elif case == "missing_model":
        approval.payload["displayItems"].pop(-3)
    elif case == "draft":
        approval.payload["sharedDraft"] = {}
    elif case == "action":
        approval.action_kind = "project_create"
    payload = build_approval_payload(approval)
    assert [action.decision for action in payload.actions] == ["deny"]
    assert "Nur zur Prüfung" not in payload.text and voice_approval_prompt(approval) is None


@pytest.mark.parametrize("local", [False, True])
async def test_pseudonymized_approval_never_arms_a_spoken_answer(monkeypatch, local):
    live = SimpleNamespace(
        internal=None, carplay_grant_id=None, pseudonymize=True, phase="listening", response_active=False, user_speaking=False,
        audio_buffer_pending=False, turns={}, playback=None, diagnostic=Mock(), turn_id=None, input_worker=None,
        prompt_played=Mock(), result_wakeup=Mock(), reading=None,
    )
    approval = SpokenApproval.for_request(uuid4(), await _handoff(monkeypatch))
    coordinator = service.VoiceCoordinator()
    if local:
        coordinator.validate = AsyncMock()
        speaker = internal.InternalVoice(coordinator, live, (), (), "test")
        monkeypatch.setattr(internal, "AsyncSessionFactory", lambda: nullcontext(None))
        monkeypatch.setattr(internal, "resolve_voice_media", AsyncMock(return_value=Mock()))
        monkeypatch.setattr(internal, "_protected_text", AsyncMock(return_value="changed"))
        spoken = []

        async def stream(_, text, *args, **kwargs):
            spoken.append(text)
            yield bytes(4)

        async def send(frame):
            if isinstance(frame, dict):
                speaker._drained.set()

        monkeypatch.setattr(internal, "stream_voice_pcm", stream)
        speaker.send = send
        await speaker._answer("Original", approval, "approval")
        assert spoken == ["Bitte prüfe die Freigabe im Chat."]
        live.prompt_played.assert_not_called()
    else:
        monkeypatch.setattr(service.RequestPseudonymizer, "protect_text", Mock(return_value="changed"))
        coordinator._play_external = AsyncMock()
        await coordinator._speak(live, "Original", approval=approval, origin="approval")
        assert coordinator._play_external.await_args.args[1:] == ("Bitte prüfe die Freigabe im Chat.", None, "approval", None)

import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tool_helpers import _context

from mato_loop_backend.agent import session_context as context
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.models import ChatSession, Message, MessageAttachment
from mato_loop_backend.permissions.policy import PermissionDecision, session_permission
from mato_loop_backend.providers.base import ProviderRequest, ToolCall
from mato_loop_backend.providers.openai_compatible import _chat_body
from mato_loop_backend.sessions.context_access import context_session_permission
from mato_loop_backend.settings import TrustLevel, general_profile, plan_profile
from mato_loop_backend.settings.session_profiles import SessionProfileSnapshot, SessionTemplate
from mato_loop_backend.tools.catalog import tool_registry


def source():
    return ChatSession(id=uuid4(), user_id=uuid4(), trust_level="public", session_profile={"context_state": {
        "revision": 1, "trust_level": "private", "blocks": [{"key": "note", "text": "private evidence"}],
    }})


def test_mode_inheritance_and_typed_context():
    session = source()
    assert context.assistant_context_mode(session, general_profile()) == "automatic"
    assert context.assistant_context_mode(session, plan_profile()) == "on_demand"
    template = SessionTemplate(name="Test", agent_ids=[general_profile().id], start_agent_id=general_profile().id, assistant_context="disabled")
    session.session_profile = template.snapshot().model_dump(mode="json")
    assert context.assistant_context_mode(session, general_profile()) == "disabled"
    assert SessionProfileSnapshot.model_validate(source().session_profile).context_state.revision == 1


@pytest.mark.parametrize(("same_session", "capability"), [(True, "session.read"), (False, "session.read_sensitive")])
async def test_private_context_only_requires_sensitive_permission_from_another_session(same_session, capability):
    target = source()
    session = target if same_session else ChatSession(id=uuid4(), user_id=target.user_id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    _, permission = await context_session_permission(db, session, target.id, TrustLevel.PUBLIC)
    assert permission.capability == capability


async def test_snapshot_is_turn_local_and_survives_revoked_permission(monkeypatch):
    session = source()
    db = AsyncMock(spec=AsyncSession)
    current = Message(id=uuid4(), role="user", content="Task", provider_data={})
    permission = session_permission(session.id)
    monkeypatch.setattr(context, "context_session_permission", AsyncMock(return_value=(session, permission)))
    monkeypatch.setattr(context, "assistant_session_id", AsyncMock(return_value=None))
    authorize = AsyncMock(return_value=PermissionDecision.ALLOW)
    run_id = uuid4()
    staged = {}
    history = ContextManager.select_history([current], None, None)
    first = await context.prepare_session_contexts(db, session, history, run_id=run_id, profile=plan_profile(), trust_level=TrustLevel.PRIVATE, authorize=authorize, turn_metadata=staged)
    assert current.provider_data == {}
    current.provider_data = {"_matoloop": staged[current.id]}
    session.session_profile["context_state"]["blocks"][0]["text"] = "replacement"
    second = await context.prepare_session_contexts(db, session, history, run_id=run_id, profile=plan_profile(), trust_level=TrustLevel.PRIVATE, authorize=authorize, turn_metadata={})
    assert second == first and "private evidence" in second[current.id]
    authorize.return_value = PermissionDecision.ASK
    assert await context.prepare_session_contexts(db, session, history, run_id=uuid4(), profile=plan_profile(), trust_level=TrustLevel.PUBLIC, authorize=authorize, turn_metadata={}) == first
    authorize.assert_awaited_once_with(permission)


async def test_assistant_context_prefix_survives_mode_changes_and_revocation(monkeypatch):
    assistant = source()
    session = ChatSession(id=uuid4(), user_id=assistant.user_id)
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(context, "assistant_session_id", AsyncMock(return_value=assistant.id))

    async def target(_db, _session, target_id, _trust):
        return (assistant if target_id == assistant.id else session), session_permission(target_id)

    monkeypatch.setattr(context, "context_session_permission", target)
    authorize = AsyncMock(return_value=PermissionDecision.ALLOW)
    first = Message(id=uuid4(), session_id=session.id, role="user", content="Start a task.")
    followup = Message(id=uuid4(), session_id=session.id, role="user", content="Plan the next step.")

    async def wire(records, profile):
        staged = {}
        contexts = await context.prepare_session_contexts(
            db, session, ContextManager.select_history(records, None, None), run_id=uuid4(), profile=profile,
            trust_level=TrustLevel.PRIVATE, authorize=authorize, turn_metadata=staged,
        )
        for item in records:
            if item.id in staged:
                item.provider_data = {"_matoloop": staged[item.id]}
        messages = ContextManager.project_fixture("Host rules.", records, session_contexts=contexts)
        return _chat_body(ProviderRequest(model="test", messages=messages))["messages"]

    before = await wire([first], general_profile())
    records = [first, followup]
    on_demand = plan_profile()
    authorize.return_value = PermissionDecision.DENY
    new_user = {"role": "user", "content": followup.content}
    assert "private evidence" in before[-1]["content"]
    for profile in (on_demand, on_demand.model_copy(update={"assistant_context": "disabled"}), general_profile()):
        followup.provider_data = {}
        assert await wire(records, profile) == [*before, new_user]


async def test_automatic_assistant_context_never_requests_approval(monkeypatch):
    session, assistant = source(), source()
    db = AsyncMock(spec=AsyncSession)
    current = Message(id=uuid4(), role="user", content="Task", provider_data={})
    monkeypatch.setattr(context, "assistant_session_id", AsyncMock(return_value=assistant.id))
    async def target(_db, _session, target_id, _trust):
        return (assistant if target_id == assistant.id else session), session_permission(target_id)
    monkeypatch.setattr(context, "context_session_permission", target)
    authorize = AsyncMock(return_value=PermissionDecision.ASK)
    staged = {}
    history = ContextManager.select_history([current], None, None)
    assert await context.prepare_session_contexts(db, session, history, run_id=uuid4(), profile=general_profile(), trust_level=TrustLevel.PRIVATE, authorize=authorize, turn_metadata=staged) == {}
    assert staged[current.id]["sessionContext"]["sources"] == []
@pytest.mark.parametrize("tool_name", ["session_state", "message_metadata"])
@pytest.mark.parametrize("source_trust", ["private", "public"])
def test_own_context_results_survive_model_changes(tool_name, source_trust):
    session_id = uuid4()
    call = {"id": "read", "name": tool_name, "arguments": {}}
    assistant = Message(id=uuid4(), session_id=session_id, role="assistant", content="", tool_calls=[call], provider_data={})
    result = Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="read", trust_level=source_trust,
                     content='{"text":"private evidence","trust_level":"public"}', provider_data={})
    projected = ContextManager.project_fixture("System", [assistant, result])
    assert "private evidence" in projected[-1]["content"]


def test_raw_agent_metadata_is_not_projected_as_provider_state():
    from mato_loop_backend.agent.projection import message_dict

    message = Message(id=uuid4(), role="assistant", content="", provider_data={
        "agent_metadata": {"note": {"data": {"text": "private evidence"}, "trustLevel": "private"}},
    })
    assert "private evidence" not in str(message_dict(message))
@pytest.mark.parametrize("name,content", [
    ("session_state", '{"blocks":[{"text":"private evidence"}],"trust_level":"private"}'),
    ("message_metadata", '{"messages":[{"namespaces":{"note":{"data":{"text":"private evidence"},"trustLevel":"private"}}}]}'),
])
def test_legacy_private_results_cannot_use_old_public_message_stamp(name, content):
    from mato_loop_backend.tools.sessions import _message_item

    message = Message(id=uuid4(), role="tool", content=content, trust_level="public")
    item, _ = _message_item(message, 12_000, {message.id: name}, TrustLevel.PUBLIC, reference_tool_results=False)
    assert "private evidence" not in item["content"]


@pytest.mark.parametrize("tool_name", ["session_state", "message_metadata"])
@pytest.mark.parametrize("source_trust,visible", [("public", True), ("private", False)])
def test_session_read_uses_persisted_result_trust(tool_name, source_trust, visible):
    from mato_loop_backend.tools.sessions import _message_item

    message = Message(id=uuid4(), role="tool", trust_level=source_trust,
                      content='{"text":"private evidence","trust_level":"public"}', provider_data={})
    item, _ = _message_item(message, 12_000, {message.id: tool_name}, TrustLevel.PUBLIC,
                            reference_tool_results=False)
    assert ("private evidence" in item["content"]) is visible


@pytest.mark.parametrize("trust,name,visible", [
    ("private", "read", True), ("public", "read", False), ("private", "session_state", False),
    ("private", "task", False), ("private", "task_stop", False),
    ("private", "memory_browse", False), ("private", "load_skill", False), ("private", "secret_input", False),
])
async def test_sensitive_session_read_only_releases_ordinary_private_results(tmp_path, trust, name, visible):
    target = ChatSession(id=uuid4(), trust_level=trust)
    call = ToolCall("history", "session_read", {"session_id": str(target.id)})
    ctx = _context(tmp_path, call)
    ctx.model_trust_level = ctx.memory_trust_level = TrustLevel.PUBLIC
    target.user_id = ctx.session.user_id
    ctx.db.scalar.return_value = target
    caller = Message(id=uuid4(), session_id=target.id, role="assistant", content="",
                     tool_calls=[{"id": "result", "name": name}])
    result = Message(id=uuid4(), session_id=target.id, role="tool", tool_call_id="result", trust_level="private",
                     content='{"text":"private evidence"}', attachments=[
                         MessageAttachment(filename="report.pdf"),
                         MessageAttachment(filename="input.pdf", metadata_json={"protectedInput": True}),
                     ])
    ctx.db.scalars.side_effect = [Mock(all=lambda: [caller, result]), Mock(all=list)]

    response = await tool_registry.execute(call, ctx)
    item = json.loads(response.content)["messages"][-1]

    ctx.ask_handler.assert_awaited_once_with(session_permission(target.id, private_access=trust == "private"))
    assert ("private evidence" in item["content"], [a["filename"] for a in item.get("attachments", [])]) == (
        visible, ["report.pdf"] if visible else [],
    )
    if visible:
        from mato_loop_backend.tools.sessions import _message_item

        captured = Message(id=uuid4(), session_id=ctx.session.id, role="tool", content=response.content,
                           trust_level=response.trust_level, attachments=[])
        forwarded, _ = _message_item(captured, 12_000, {captured.id: "session_read"}, TrustLevel.PUBLIC,
                                     reference_tool_results=False, private_session_access=True)
        assert "private evidence" not in forwarded["content"] and str(target.id) not in forwarded["content"]
        result.content = "x" * 11_990 + " private-part" + "@" + "example.org"
        clipped, _ = _message_item(result, 12_000, {result.id: "read"}, TrustLevel.PUBLIC,
                                   reference_tool_results=False, private_session_access=True)
        assert clipped["truncated"] and "private-" not in json.dumps(clipped)


def test_session_read_keeps_private_result_with_its_run_when_call_ids_repeat():
    from mato_loop_backend.agent.projection import _ToolHistory
    from mato_loop_backend.tools.sessions import _message_item

    first, second = str(uuid4()), str(uuid4())
    calls = [Message(id=uuid4(), role="assistant", tool_calls=[{"id": "reused", "name": name}],
                     provider_data={"_matoloop": {"runId": run_id}})
             for name, run_id in (("session_state", first), ("shell_run", second))]
    result = Message(id=uuid4(), role="tool", tool_call_id="reused", trust_level="private",
                     content='{"text":"private evidence","trust_level":"public"}',
                     provider_data={"_matoloop": {"runId": first}})
    item, _ = _message_item(result, 12_000, _ToolHistory([*calls, result]).names,
                            TrustLevel.PUBLIC, reference_tool_results=False)
    assert "private evidence" not in item["content"]

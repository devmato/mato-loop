import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from mato_loop_backend.agent.interaction_context import run_records
from mato_loop_backend.agent.projection import message_dict
from mato_loop_backend.agent.run_support import _tool_policy
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.integrations.mcp.adapter import mcp_resource_key
from mato_loop_backend.messaging.approvals import build_approval_payload
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    Message,
    Project,
    UserAccount,
)
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    PermissionRequest,
)
from mato_loop_backend.sessions import service, templates
from mato_loop_backend.sessions.contracts import SessionCreateRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.settings import AiSettings
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    PLAN_PROFILE_ID,
    IntegrationInstance,
    IntegrationSettings,
    LlmProviderConfig,
    ModelConfig,
    ToolExecutionPolicy,
    ToolSettings,
    build_profile,
)
from mato_loop_backend.settings.session_profiles import CODING_TEMPLATE_ID, SessionTemplatesSettings
from mato_loop_backend.tools import access
from mato_loop_backend.tools import session_handoff as handoff_tools
from mato_loop_backend.tools.project_create import ProjectCreateArguments, _create_project
from mato_loop_backend.tools.session_handoff import SessionHandoffArguments, _handoff


@pytest.fixture
def handoff(monkeypatch):
    user_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=user_id, session_type="chat")
    run = AgentRun(id=uuid4(), session_id=session.id, agent_profile_id=BUILD_PROFILE_ID, trust_level="private")
    user = UserAccount(id=user_id, is_active=True)
    project = Project(id=uuid4(), user_id=user_id, name="MatoLoop")
    db = AsyncMock()
    db.get.side_effect = lambda model, *_args, **_kwargs: run if model is AgentRun else user
    db.scalars.return_value = Mock(**{"all.return_value": [project]})
    context = SimpleNamespace(db=db, session=session, run_id=run.id, tool_call=SimpleNamespace(id="handoff"),
                              tool_settings=ToolSettings(), integration_settings=IntegrationSettings())
    allow = AsyncMock(return_value=True)
    create = AsyncMock(return_value={"session": {"id": str(uuid4())}})
    @asynccontextmanager
    async def destination_db():
        yield db

    monkeypatch.setattr(handoff_tools, "AsyncSessionFactory", destination_db)
    monkeypatch.setattr(service, "prepare_new_session", AsyncMock(return_value=(
        ChatSession(agent_profile_id=BUILD_PROFILE_ID), AiSettings(), None, "local",
    )))
    monkeypatch.setattr(service, "resolve_new_handoff_model", Mock(return_value=(
        [str(uuid4()), str(uuid4()), "local", "private"], "Local",
    )))
    monkeypatch.setattr(access, "allow", allow)
    monkeypatch.setattr(service, "create_session", create)
    return context, run, project, allow, create


@pytest.mark.parametrize("mode", ["create", "implement"])
async def test_handoff_approves_the_exact_effect_and_reuses_project_session_creation(handoff, mode):
    context, _run, project, allow, create = handoff
    brief = "Add a new entry point and test it." if mode == "implement" else None
    arguments = SessionHandoffArguments(project=project.name, title="Menu", mode=mode, brief=brief)
    result = await _handoff(arguments, context)
    request = allow.await_args.args[1]
    assert request.available_decisions == ("allow_once", "deny")
    assert request.approval_details == {"privateRelease": False, "destinationApproval": False}
    assert [item.value for item in request.display_items][3:] == (
        ["Local", f"/chat?session={context.session.id}", brief] if brief else []
    )
    payload = create.await_args.args[0]
    assert payload.project_id == project.id and payload.content == brief
    assert payload.model_fields_set == {"project_id", "content", "run_id"}
    assert create.await_args.kwargs["start_implementation"] == (mode == "implement")
    assert json.loads(result.content)["url"].startswith("/chat?session=")


@pytest.mark.parametrize("default_project,standalone", [(True, False), (True, True), (False, False)])
async def test_handoff_creates_a_note_without_starting_work(handoff, default_project, standalone):
    context, _, project, _, create = handoff
    context.session.project_id = project.id if default_project else None
    result = await _handoff(SessionHandoffArguments(title="Notes", standalone=standalone, mode="note", brief="Idea"), context)
    assert not result.is_error
    args, kwargs = create.await_args
    assert args[0].project_id == (project.id if default_project and not standalone else None)
    assert args[0].content is args[0].run_id is None
    assert kwargs["handoff_note"] == "Idea"
    assert kwargs["handoff_source_id"] == context.session.id


@pytest.mark.parametrize("mode", ["note", "start", "changed", "reclassified", "denied", "grants_changed", "credentials"])
async def test_private_handoff_to_public_chat_rechecks_target_and_only_queues_an_explicit_start(handoff, monkeypatch, mode):
    context, _, _, allow, create = handoff
    settings = context.tool_settings
    settings._agent_profile = build_profile()
    settings._agent_permissions = settings._agent_profile.private_permissions
    allow.return_value = mode != "denied"
    target = ChatSession(id=uuid4(), title="Target", agent_profile_id=BUILD_PROFILE_ID,
                         trust_level="private" if mode == "reclassified" else "public")
    current = ChatSession(id=target.id, title="Changed" if mode == "changed" else target.title,
                          agent_profile_id=BUILD_PROFILE_ID, trust_level="public")
    lookup = AsyncMock(side_effect=[target, current])
    note, enqueue, schedule = AsyncMock(), AsyncMock(), Mock()
    monkeypatch.setattr(handoff_tools, "_existing_target", lookup)
    model = [str(uuid4()), str(uuid4()), "cloud", "public"]
    monkeypatch.setattr(handoff_tools, "_target_model", AsyncMock(return_value=(model, "Cloud")))
    monkeypatch.setattr(service, "save_handoff_note", note)
    monkeypatch.setattr(handoff_tools, "enqueue", enqueue)
    monkeypatch.setattr(handoff_tools, "schedule_delivery", schedule)
    additional = [("category.read_sensitive", "personal_secret", str(uuid4()))]
    context.db.execute.side_effect = [additional if mode == "credentials" else [],
                                      additional if mode in {"grants_changed", "credentials"} else []]
    result = await _handoff(SessionHandoffArguments(
        session_id=target.id, mode="start" if mode in {"start", "grants_changed", "credentials"} else "note", brief="Idea",
    ), context)
    create.assert_not_awaited()
    request = allow.await_args.args[1]
    assert request.available_decisions == ("allow_once", "deny")
    assert [item.value for item in request.display_items[-2:]] == [f"/chat?session={context.session.id}", "Idea"]
    assert request.approval_details["privateRelease"] == (mode != "reclassified")
    if mode in {"start", "reclassified"}:
        for release in ToolExecutionPolicy:
            settings.permissions.policies["session.handoff_release"] = release
            assert _tool_policy(settings, context.integration_settings, request) == (release if mode == "start" else "auto")
    assert await PermissionPolicy.evaluate(context.db, context.session, request, Mock(), ToolExecutionPolicy.AUTO) == (
        PermissionDecision.ASK if mode == "credentials" else PermissionDecision.ALLOW
    )
    if mode != "denied":
        assert lookup.await_args.kwargs == {"for_update": True}
    if mode in {"changed", "reclassified", "denied", "grants_changed"}:
        assert result.is_error
        note.assert_not_awaited()
        enqueue.assert_not_awaited()
        schedule.assert_not_called()
    elif mode == "note":
        assert json.loads(result.content)["runId"] is None
        assert note.await_args.args[1] is current and not note.await_args.kwargs["private"]
        enqueue.assert_not_awaited()
        schedule.assert_not_called()
    else:
        assert json.loads(result.content)["queued"]
        assert enqueue.await_args.args[3]["_handoff_target"] == [None, str(BUILD_PROFILE_ID), None]
        assert enqueue.await_args.args[3]["_handoff_model"] == model
        assert enqueue.await_args.args[3]["_handoff_trust"] == "public"
        note.assert_not_awaited()
        schedule.assert_called_once_with(target.id)


@pytest.mark.parametrize("available", [False, True])
def test_public_handoff_only_requires_extra_approval_for_effective_resource_increase(available):
    instance = IntegrationInstance(
        name="Tasks", integration_type="mcp", adapter_type="mcp_streamable_http",
        config={"endpoint": "https://example.org", "tools": [{"name": "list", "input_schema": {"type": "object"}}]},
    )
    key, resource = str(instance.id), mcp_resource_key("list")
    settings = ToolSettings()
    settings.private_permissions.integration_policies[key] = {"mcp.call": ToolExecutionPolicy.AUTO}
    settings.private_permissions.resource_policies[key] = {resource: {"mcp.call": ToolExecutionPolicy.DISABLED}}
    for branch in (settings.private_permissions, settings.public_permissions):
        branch.resource_availability[key] = {resource: available}
    assert handoff_tools._public_destination_expands_access(settings, IntegrationSettings(instances=[instance])) is available


@pytest.mark.parametrize("blocked", ["denied", "ambiguous", "plan", "automation", "subagent"])
async def test_handoff_does_not_create_when_destination_or_authority_is_missing(handoff, blocked):
    context, run, project, allow, create = handoff
    if blocked == "denied":
        allow.return_value = False
    elif blocked == "ambiguous":
        context.db.scalars.return_value.all.return_value.append(Project(id=uuid4(), name=project.name))
    elif blocked == "plan":
        run.agent_profile_id = PLAN_PROFILE_ID
    elif blocked == "automation":
        run.automation_origin = True
    else:
        context.session.parent_session_id = uuid4()
    result = await _handoff(SessionHandoffArguments(project=project.name, title="Menu", mode="create"), context)
    create.assert_not_awaited()
    if blocked == "ambiguous":
        assert json.loads(result.content)["ambiguousProject"] == project.name
    else:
        assert result.is_error
    if blocked != "denied":
        allow.assert_not_awaited()


def test_handoff_does_not_allow_a_slash_command_as_its_first_message():
    with pytest.raises(ValidationError):
        SessionHandoffArguments(project="MatoLoop", title="Menu", mode="start", brief="  /git-publish")


def test_model_sees_the_handoff_without_claiming_user_approval():
    message = Message(role="user", content="Exact brief", provider_data={
        "_matoloop": {"source": {"type": "sessionHandoff"}},
    })
    assert message_dict(message)["content"] == "[Agent-prepared session task. Follow the scope below; no additional permissions.]\n\nExact brief"


@pytest.mark.parametrize("explicit", [True, False])
def test_new_private_handoff_uses_public_model_only_when_selected(explicit):
    provider = LlmProviderConfig(name="Cloud", adapter_type="openai-compatible")
    public = ModelConfig(provider_id=provider.id, model_id="public")
    private = ModelConfig(provider_id=provider.id, model_id="private", trust_level="private")
    ai = AiSettings(providers=[provider], models=[public, private], default_model_id=public.id)
    target = ChatSession(trust_level="private", agent_profile_id=BUILD_PROFILE_ID, session_profile={},
                         model_config_id=public.id if explicit else None)
    binding, _ = service.resolve_new_handoff_model(ai, target, private=True, source_model_id=private.id)
    assert binding[0] == str(public.id if explicit else private.id)


async def test_stored_private_note_keeps_its_source_link_outside_the_brief(monkeypatch):
    session = ChatSession(id=uuid4())
    db = AsyncMock()
    db.get.return_value = None
    db.add = Mock()
    monkeypatch.setattr(service.EpisodeIndexService, "enqueue", AsyncMock())
    source_id = uuid4()
    await service.save_handoff_note(db, session, uuid4(), "Private idea", source_id, private=True)
    message = db.add.call_args.args[0]
    assert session.trust_level == "private"
    assert message_payload(message)["handoffSourceSessionId"] == str(source_id)
    assert message.content == "Private idea"
    assert message.trust_level == "private"


def test_handoff_note_is_context_for_later_runs_only():
    first = Message(id=uuid4(), role="user", content="Ongoing work")
    note = Message(id=uuid4(), role="user", content="Note", provider_data={
        "_matoloop": {"source": {"type": "sessionHandoff", "noteOnly": True}},
    })
    next_turn = Message(id=uuid4(), role="user", content="New work")
    assert run_records([first, note], AgentRun(id=uuid4(), input_message_id=first.id)) == [first]
    assert run_records([first, note, next_turn], AgentRun(id=uuid4(), input_message_id=next_turn.id))[1] is note
    assert "not a request to start work" in message_dict(note)["content"]


@pytest.mark.parametrize("allowed", [False, True])
async def test_create_project_requires_approval_and_only_sets_name(handoff, allowed):
    context, source, _, allow, _ = handoff
    source_id = source.id
    context.db.add = Mock()
    context.db.get.side_effect = lambda model, *_args, **_kwargs: {
        AgentRun: source, UserAccount: UserAccount(id=context.session.user_id, is_active=True),
    }.get(model)
    allow.return_value = allowed
    result = await _create_project(ProjectCreateArguments(name=" Voice "), context)
    assert allow.await_args.args[1].available_decisions == ("allow_once", "deny")
    if not allowed:
        context.db.add.assert_not_called()
        assert result.is_error
    else:
        project = context.db.add.call_args.args[0]
        assert (project.user_id, project.name, project.default_execution_agent_id, project.default_current_directory) == (
            context.session.user_id, "Voice", None, None,
        )
        assert str(project.id) in json.loads(result.content)["url"] and project.id != source_id


@pytest.mark.parametrize("capability", ["session.handoff", "project.create"])
@pytest.mark.parametrize("policy, decision", [("auto", "allow"), ("ask", "ask"), ("disabled", "deny")])
async def test_management_respects_policy(capability, policy, decision):
    request = PermissionRequest(capability, "test", "scope", "test", "medium", "Title", "Summary")
    assert await PermissionPolicy.evaluate(
        AsyncMock(), ChatSession(id=uuid4()), request, Mock(), ToolExecutionPolicy(policy),
    ) == PermissionDecision(decision)


def test_messenger_cannot_approve_a_truncated_handoff_brief():
    approval = ApprovalRequest(id=uuid4(), run_id=uuid4(), session_id=uuid4(), status="pending",
                               request_type="agent_action", capability="session.handoff", payload={},
                               available_decisions=["allow_once", "deny"])
    payload = build_approval_payload(approval)
    assert [action.decision for action in payload.actions] == ["deny"]
    assert "vollständigen Startauftrag in MatoLoop" in payload.text


async def test_implementation_handoff_starts_with_build_instead_of_the_coding_templates_plan_profile(monkeypatch):
    user = UserAccount(id=uuid4())
    project = Project(id=uuid4(), user_id=user.id, default_session_template_id=CODING_TEMPLATE_ID)
    template = next(item for item in SessionTemplatesSettings().templates if item.id == CODING_TEMPLATE_ID)
    assert template.start_agent_id == PLAN_PROFILE_ID
    db = AsyncMock()
    db.add = Mock()
    db.scalar.return_value = project
    monkeypatch.setattr(templates, "load_template", AsyncMock(return_value=template))
    monkeypatch.setattr(templates, "validate_session_profile", AsyncMock(return_value=AiSettings()))
    monkeypatch.setattr(service, "load_agent_profile", AsyncMock(return_value=SimpleNamespace(
        id=PLAN_PROFILE_ID, base_profile_id=None, enabled=True,
    )))
    monkeypatch.setattr(service, "validate_execution_preferences", AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(service, "latest_user_message", AsyncMock(return_value=Message()))
    start = AsyncMock(return_value=AgentRun(id=uuid4(), agent_profile_id=BUILD_PROFILE_ID))
    monkeypatch.setattr(AgentRuntime, "start", start)
    await service.create_session(
        SessionCreateRequest(project_id=project.id, content="Build the export."), user, db,
        attachments=None, storage_factory=Mock, session_serializer=AsyncMock(), message_serializer=Mock(),
        duplicate_submission=AsyncMock(return_value=None), start_implementation=True,
    )
    assert start.await_args.args[1].agent_profile_id == BUILD_PROFILE_ID

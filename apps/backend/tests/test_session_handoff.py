import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from mato_loop_backend.agent.projection import message_dict
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.messaging.approvals import build_approval_actions, build_approval_prompt_text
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
from mato_loop_backend.settings import AiSettings
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    PLAN_PROFILE_ID,
    ToolExecutionPolicy,
    ToolSettings,
)
from mato_loop_backend.settings.session_profiles import CODING_TEMPLATE_ID, SessionTemplatesSettings
from mato_loop_backend.tools import access
from mato_loop_backend.tools.session_handoff import SessionHandoffArguments, _handoff


@pytest.fixture
def handoff(monkeypatch):
    user_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=user_id, session_type="chat")
    run = AgentRun(id=uuid4(), session_id=session.id)
    user = UserAccount(id=user_id, is_active=True)
    project = Project(id=uuid4(), user_id=user_id, name="MatoLoop")
    db = AsyncMock()
    db.get.side_effect = lambda model, *_args, **_kwargs: run if model is AgentRun else user
    db.scalars.return_value = Mock(**{"all.return_value": [project]})
    context = SimpleNamespace(db=db, session=session, run_id=run.id, tool_call=SimpleNamespace(id="handoff"),
                              tool_settings=ToolSettings())
    allow = AsyncMock(return_value=True)
    create = AsyncMock(return_value={"session": {"id": str(uuid4())}})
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
    assert [item.value for item in request.display_items][3:] == ([brief] if brief else [])
    payload = create.await_args.args[0]
    assert payload.project_id == project.id and payload.content == brief
    assert payload.model_fields_set == {"project_id", "content", "run_id"}
    assert create.await_args.kwargs["start_implementation"] == (mode == "implement")
    assert json.loads(result.content)["url"].startswith("/chat?session=")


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


def test_model_sees_the_approved_handoff_as_such():
    message = Message(role="user", content="Exact brief", provider_data={
        "_matoloop": {"source": {"type": "sessionHandoff"}},
    })
    assert message_dict(message)["content"] == "[Agent-prepared project handoff approved by the user.]\n\nExact brief"


async def test_handoff_requires_action_approval_even_with_automatic_policy():
    request = PermissionRequest("session.handoff", "session_handoff", "scope", "session_handoff", "medium", "Title", "Summary")
    assert await PermissionPolicy.evaluate(
        AsyncMock(), ChatSession(id=uuid4()), request, Mock(), ToolExecutionPolicy.AUTO,
    ) == PermissionDecision.ASK


def test_messenger_cannot_approve_a_truncated_handoff_brief():
    approval = ApprovalRequest(request_type="agent_action", capability="session.handoff", payload={},
                               available_decisions=["allow_once", "deny"])
    assert [action.decision for action in build_approval_actions(approval)] == ["deny"]
    assert "vollständigen Startauftrag in MatoLoop" in build_approval_prompt_text(approval)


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

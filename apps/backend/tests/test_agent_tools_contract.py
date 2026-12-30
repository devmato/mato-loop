import asyncio
import hashlib
import ipaddress
import json
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
import zxingcpp
from document_helpers import pdf_bytes
from PIL import Image
from pydantic import BaseModel, ValidationError
from skill_helpers import store_skill
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import make_transient_to_detached
from tool_helpers import _context, _session, _settings_record

import mato_loop_backend.files.access as mock_files_access
import mato_loop_backend.integrations.registry as integration_registry
import mato_loop_backend.tools.access as mock_tools_access
import mato_loop_backend.tools.automations as mock_tools_automations
import mato_loop_backend.tools.catalog as mock_tools_catalog
import mato_loop_backend.tools.coding as mock_tools_coding
import mato_loop_backend.tools.computer as mock_tools_computer
import mato_loop_backend.tools.identity as mock_tools_identity
import mato_loop_backend.tools.media as mock_tools_media
import mato_loop_backend.tools.memory as mock_tools_memory
import mato_loop_backend.tools.personal_integrations as mock_personal_integrations
import mato_loop_backend.tools.personal_settings as mock_personal_settings
import mato_loop_backend.tools.skills as mock_tools_skills
import mato_loop_backend.tools.web as mock_tools_web
import mato_loop_backend.tools.web as tools_web
import mato_loop_backend.web.fetch as web_fetch
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    _sanitize_tool_result_reference_fields,
    _tool_result_reference,
    message_dict,
)
from mato_loop_backend.agent.run_support import (
    _argument_edit_payload,
    _run_action_scope,
    _tool_policy,
)
from mato_loop_backend.agent.turn_tools import select_turn_tools
from mato_loop_backend.error_contract import describe_error
from mato_loop_backend.files.search import MAX_MATCH_TEXT, MAX_SEARCH_RESULTS, RootFileSearch
from mato_loop_backend.files.service import FileRoot, RootFileError, RootFileService
from mato_loop_backend.integrations.contracts import (
    IntegrationAdapterDefinition,
    IntegrationContributions,
    IntegrationResource,
    ToolContribution,
)
from mato_loop_backend.integrations.youtube_transcript.client import TranscriptResult
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.media.processing import AttachmentProcessingError
from mato_loop_backend.memory.retrieval import (
    MemoryRetrieval,
    MemoryRetrievalService,
    MemoryRetrievalStrategy,
    MemoryRetrieveMode,
)
from mato_loop_backend.models import (
    AgentRun,
    Automation,
    AutomationRun,
    AutomationSchedule,
    ChatSession,
    ExecutionAgent,
    MemoryRecord,
    Message,
    MessageAttachment,
)
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    PermissionRequest,
    personal_settings_permission,
)
from mato_loop_backend.permissions.resolution import tool_execution_policy
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings import (
    GENERAL_PROFILE_ID,
    AgentProfilesSettings,
    AgentProfileUnavailable,
    AiProviderSettings,
    AiSettings,
    EffectiveAgentIdentity,
    InstanceLimits,
    InstanceSkillsSettings,
    IntegrationInstance,
    IntegrationSettings,
    MemorySettings,
    PersonaProfile,
    SettingsStore,
    SkillDefinition,
    SkillsSettings,
    ToolExecutionPolicy,
    ToolSettings,
    TrustLevel,
    UserAgentIdentitySettings,
    UserIntegrationSettings,
    UserProfileSettings,
)
from mato_loop_backend.settings.models import (
    GITHUB_REPO_OPS_SKILL_ID,
    ModelConfig,
    build_profile,
    plan_profile,
)
from mato_loop_backend.skill_packages import (
    MAX_SKILL_BYTES,
    SkillFile,
    SkillPackage,
    parse_skill_md,
    skill_md,
)
from mato_loop_backend.skill_resources import read_draft
from mato_loop_backend.skills import RunSkillState, SkillService
from mato_loop_backend.tools.actions import ApprovalEditField, ToolAction
from mato_loop_backend.tools.arguments import (
    AutomationScheduleArguments,
    CreateAutomationArguments,
    EditAutomationArguments,
    MemoryWriteArguments,
    PersonalSettingsArguments,
    ReadArguments,
    TaskArguments,
    TaskStopArguments,
    UpdateUserProfileArguments,
)
from mato_loop_backend.tools.catalog import ToolRegistry, tool_registry
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import (
    ToolArgumentsEdited,
    ToolAttachment,
    ToolDefinition,
    ToolResult,
)
from mato_loop_backend.tools.registry import BoundTool, EffectiveToolSet
from mato_loop_backend.tools.result_refs import protect_result
from mato_loop_backend.tools.secrets import available_secret_references
from mato_loop_backend.web.fetch import DownloadedFile, WebFetchError, WebFetchImage, WebFetchResult


class _RequiredArguments(BaseModel):
    value: str


class _SharedArguments(BaseModel):
    integration_id: UUID
    resource_key: str
    value: str


class _EmptyArguments(BaseModel):
    pass


class _SharedConfig(BaseModel):
    endpoint: str


async def _successful_handler(_arguments, _context) -> ToolResult:
    return ToolResult.json({"ok": True})


@pytest.mark.parametrize("declaration", [{}, {"category": "unknown"}, {
    "category": "read", "default": ToolExecutionPolicy.AUTO, "allowed_policies": (ToolExecutionPolicy.ASK,),
}])
def test_tool_action_requires_a_valid_declaration(declaration):
    with pytest.raises((TypeError, ValueError), match="category|default"):
        ToolAction("example.read", "Lesen", **declaration)


@pytest.mark.parametrize("contributed", [False, True])
@pytest.mark.parametrize("override,error", [({"category": "write"}, "conflicting categories"), ({"default": ToolExecutionPolicy.AUTO}, "conflicting defaults")])
def test_tool_registry_rejects_conflicting_action_defaults(monkeypatch, contributed, override, error):
    read = ToolAction("example.shared", "Aktion", category="read")
    write = ToolAction("example.shared", "Aktion", **{"category": "read", **override})
    if not contributed:
        with pytest.raises(ValueError, match=error):
            ToolRegistry([], group_actions={"example": (read, write)})
    else:
        registry = ToolRegistry([], group_actions={"example": (read,)})
        monkeypatch.setattr(mock_tools_catalog, "effective_integration_contributions", lambda _: IntegrationContributions(tools=(
            ToolContribution(name="example", description="Example", arguments_model=_EmptyArguments, handler=_successful_handler, actions=(write,)),
        )))
        with pytest.raises(ValueError, match=error):
            registry.policy_actions(IntegrationSettings())


async def test_sqlalchemy_tool_errors_reach_runtime_rollback() -> None:
    async def handler(_arguments, _context):
        raise SQLAlchemyError("database failed")

    definition = ToolDefinition("database_test", "Test", _EmptyArguments, handler)
    call = ToolCall("database-test", "database_test", {})

    with pytest.raises(SQLAlchemyError, match="database failed"):
        await ToolRegistry([definition]).execute(call, Mock())


async def test_task_tool_has_bounded_prompt_and_delegates(tmp_path) -> None:
    child = str(uuid4())
    start = {"description": "Translate", "prompt": " Translate this text "}
    for args in ({"tasks": [start]}, {"prompt": "Inspect"}, {"description": "Inspect"},
                 {**start, "prompt": " "}, {**start, "description": " "}, {**start, "prompt": "x" * 8_001},
                 {**start, "session_id": child}, {"session_id": child, "prompt": "Continue", "stop": False}):
        with pytest.raises(ValidationError):
            TaskArguments(**args)
    call = ToolCall("task-1", "task", start)
    context = _context(tmp_path, call)
    context.task_handler = AsyncMock(return_value=ToolResult("findings", {}))
    rejected = await tool_registry.execute(ToolCall("bad", "task_stop", {"session_id": child, "prompt": "x"}), context)
    assert rejected.is_error
    context.task_handler.assert_not_awaited()
    result = await tool_registry.execute(call, context)
    assert result.content == "findings"
    context.task_handler.assert_awaited_once_with(TaskArguments(description="Translate", prompt="Translate this text"))
    await tool_registry.execute(ToolCall("again", "task", {"session_id": child, "prompt": "Continue"}), context)
    context.task_handler.assert_awaited_with(TaskArguments(session_id=child, prompt="Continue"))
    await tool_registry.execute(ToolCall("stop", "task_stop", {"session_id": child}), context)
    context.task_handler.assert_awaited_with(TaskStopArguments(session_id=child))
    schemas = {item["name"]: item["parameters"] for item in tool_registry.schemas(IntegrationSettings())}
    assert set(schemas["task"]["properties"]) == {"description", "prompt", "session_id", "input_files"}
    assert schemas["task"]["properties"]["prompt"]["maxLength"] == 8_000
    assert schemas["task"]["required"] == ["prompt"]
    assert set(schemas["task_stop"]["properties"]) == {"session_id"}
    assert schemas["task_stop"]["required"] == ["session_id"]


@pytest.mark.parametrize("trust", [TrustLevel.PRIVATE, TrustLevel.PUBLIC])
@pytest.mark.parametrize("decision", [PermissionDecision.ALLOW, PermissionDecision.ASK, PermissionDecision.DENY, PermissionDecision.USER_DENIED])
async def test_permission_preparation_never_executes_the_proposed_write(tmp_path, monkeypatch, trust, decision):
    import mato_loop_backend.tools.permissions as permissions

    call = ToolCall("prepare", "request_session_permissions", {"requests": [{
        "tool": "write_file", "arguments": {"root": "files", "path": "report.txt", "content": "must not be written"},
    }]})
    context = _context(tmp_path, call)
    context.model_trust_level = trust
    context.tool_settings.select_trust(trust)
    monkeypatch.setattr(permissions, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=IntegrationSettings()))
    async def authorize(_request, check_only=False):
        if decision == PermissionDecision.USER_DENIED:
            return PermissionDecision.ASK if check_only else decision
        return decision if check_only else PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=authorize)
    result = await tool_registry.execute(call, context)
    assert result.is_error == (decision in (PermissionDecision.DENY, PermissionDecision.USER_DENIED))
    assert context.user_denied == (decision == PermissionDecision.USER_DENIED)
    assert not (context.root_files.session_storage.session_path(context.session.id) / "files" / "report.txt").exists()
    assert tool_execution_policy(ToolSettings().select_trust(trust), "permissions.request") == ToolExecutionPolicy.AUTO
    if decision == PermissionDecision.ASK:
        assert context.ask_handler.await_args.args[0].available_decisions == ("allow_session", "deny")


async def test_permission_preparation_checks_web_access_without_executing_it(tmp_path, monkeypatch):
    import mato_loop_backend.tools.permissions as permissions

    search = IntegrationInstance(
        name="Search", integration_type="search", adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    call = ToolCall("prepare", "request_session_permissions", {"requests": [
        {"tool": "web_search", "arguments": {"query": "MatoLoop"}},
        {"tool": "webfetch", "arguments": {"url": "https://example.com/page"}},
    ]})
    context = _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.AUTO)
    context.tool_settings.web_search.primary_provider = f"searxng:{search.id}"
    monkeypatch.setattr(permissions, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=IntegrationSettings(instances=[search])))
    for operation in ("search_web", "fetch_web"):
        monkeypatch.setattr(mock_tools_web, operation, AsyncMock(side_effect=AssertionError("Unexpected web access")))

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content) == {"permissionsReady": True, "executed": False}


@pytest.mark.parametrize(("target", "code", "field", "params"), [
    ({"tool": "functions.write_file", "arguments": {}},
     "tool.invalidArguments", "requests.1.tool", {"reason": "invalid_choice"}),
    ({"tool": "write_file", "arguments": {"root": "files", "path": "report.txt"}},
     "tool.invalidArguments", "requests.1.arguments.content", {"reason": "invalid_value", "hint": "Set exactly one of content, protected_content or data_ref."}),
    ({"tool": "notify", "arguments": {"title": "Ready", "body": "Report ready"}},
     "permission.preflightUnavailable", "requests.1", None),
])
async def test_permission_preparation_identifies_failed_target(tmp_path, monkeypatch, target, code, field, params):
    import mato_loop_backend.tools.permissions as permissions

    call = ToolCall("prepare", "request_session_permissions", {"requests": [
        {"tool": "write_file", "arguments": {"root": "files", "path": "report.txt", "content": "text"}},
        target,
    ]})
    context = _context(tmp_path, call)
    context.ask_handler = AsyncMock(return_value=PermissionDecision.ALLOW)
    monkeypatch.setattr(permissions, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=IntegrationSettings()))

    result = await tool_registry.execute(call, context)
    error = json.loads(result.content)["error"]

    assert (error["code"], error["field"], error.get("params")) == (code, field, params)


@pytest.mark.parametrize("blocked_by", ["policy", "delegation"])
async def test_permission_preparation_cannot_offer_disabled_targets(tmp_path, monkeypatch, blocked_by):
    import mato_loop_backend.tools.permissions as permissions

    call = ToolCall("prepare", "request_session_permissions", {"requests": [{
        "tool": "write_file", "arguments": {"root": "files", "path": "report.txt", "content": "text"},
    }]})
    context = _context(tmp_path, call)
    if blocked_by == "policy":
        for capability in ("session.files.write", "filesystem.write"):
            context.tool_settings.private_permissions.policies[capability] = ToolExecutionPolicy.DISABLED
    else:
        context.tool_settings._delegation_ceiling = {"toolNames": ["request_session_permissions"]}
    monkeypatch.setattr(permissions, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=IntegrationSettings()))
    result = await tool_registry.execute(call, context)
    assert result.is_error
    context.ask_handler.assert_not_awaited()


async def test_delegated_file_handler_rejects_internal_root_before_permissions(tmp_path) -> None:
    call = ToolCall("read", "read", {"root": "files", "path": "note.txt"})
    context = _context(tmp_path, call)
    context.session.parent_session_id = uuid4()

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "tool.unavailable"
    context.ask_handler.assert_not_awaited()


async def test_bound_tool_defaults_fill_only_fully_omitted_arguments(tmp_path) -> None:
    received = []

    async def handler(arguments, _context):
        received.append(arguments)
        return ToolResult.json({"ok": True})

    definition = ToolDefinition("example", "Example tool", _SharedArguments, handler)
    registry = ToolRegistry([])
    effective = EffectiveToolSet(
        registry,
        {
            "example": BoundTool(
                definition,
                default_arguments={
                    "integration_id": str(uuid4()),
                    "resource_key": "default",
                },
            )
        },
    )
    schema = effective.schemas()[0]
    assert schema["parameters"]["required"] == ["value"]
    assert schema["description"] == "Example tool"

    omitted = ToolCall("omitted", "example", {"value": "first"})
    result = await effective.execute(omitted, _context(tmp_path, omitted))
    assert result.is_error is False
    assert received[-1].resource_key == "default"

    explicit_id = uuid4()
    explicit = ToolCall(
        "explicit",
        "example",
        {
            "integration_id": str(explicit_id),
            "resource_key": "explicit",
            "value": "second",
        },
    )
    result = await effective.execute(explicit, _context(tmp_path, explicit))
    assert result.is_error is False
    assert received[-1].integration_id == explicit_id
    assert received[-1].resource_key == "explicit"

    partial = ToolCall(
        "partial", "example", {"resource_key": "explicit", "value": "third"}
    )
    result = await effective.execute(partial, _context(tmp_path, partial))
    assert result.is_error is True
    assert result.metadata["errorCode"] == "tool.invalidArguments"


async def test_argument_edit_is_persisted_before_validated_retry(tmp_path) -> None:
    events = []

    async def handler(arguments, _context):
        events.append(("execute", arguments.value))
        if arguments.value == "original":
            raise ToolArgumentsEdited(((('value',), "edited"),))
        return ToolResult.json({"value": arguments.value})

    async def persist(arguments):
        events.append(("persist", arguments["value"]))

    definition = ToolDefinition(
        "example",
        "Example tool",
        _RequiredArguments,
        handler,
        approval_edit_fields=(ApprovalEditField(("value",), "Wert", required=True),),
    )
    effective = EffectiveToolSet(ToolRegistry([]), {"example": BoundTool(definition)})
    call = ToolCall("edit", "example", {"value": "original"})
    context = _context(tmp_path, call)
    context.arguments_edited_handler = persist

    result = await effective.execute(call, context)

    assert events == [
        ("execute", "original"),
        ("persist", "edited"),
        ("execute", "edited"),
    ]
    assert call.arguments == {"value": "edited"}
    assert context.approval_resolution["argument_edit_approved"]
    assert result.metadata["userEdited"] is True


async def test_argument_edit_rejects_undeclared_path(tmp_path) -> None:
    async def handler(_arguments, _context):
        raise ToolArgumentsEdited(((('other',), "edited"),))

    definition = ToolDefinition(
        "example",
        "Example tool",
        _RequiredArguments,
        handler,
        approval_edit_fields=(ApprovalEditField(("value",), "Wert"),),
    )
    effective = EffectiveToolSet(ToolRegistry([]), {"example": BoundTool(definition)})
    call = ToolCall("edit", "example", {"value": "original"})

    result = await effective.execute(call, _context(tmp_path, call))

    assert result.metadata["errorCode"] == "approval.requestChanged"
    assert call.arguments == {"value": "original"}


def test_argument_edit_uses_date_input_for_all_day_event() -> None:
    definition = SimpleNamespace(
        name="calendar_create_event",
        approval_edit_fields=(
            ApprovalEditField(("timing", "start"), "Beginn", "temporal", True),
        )
    )

    payload = _argument_edit_payload(
        definition,
        {"timing": {"type": "allDay", "start": "2026-09-20"}},
    )

    assert payload is not None
    assert payload["fields"][0]["inputType"] == "date"
    assert payload["fields"][0]["value"] == "2026-09-20"


def _definition(name: str = "example") -> ToolDefinition:
    return ToolDefinition(name, "Example tool", _RequiredArguments, _successful_handler)


def _session_read_records(context: ToolContext, messages: list[Message], runs=()) -> None:
    context.db.scalars.side_effect = lambda statement: Mock(all=Mock(
        return_value=list(runs) if "FROM agent_runs" in str(statement) else messages,
    ))


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize("alias", ["Server", ""])
@pytest.mark.parametrize("saved_settings", [False, True])
@pytest.mark.parametrize("browser_mode", ["enabled", "disabled", "profile_excluded"])
async def test_execution_agent_tools_list_and_switch_with_scoped_approval(monkeypatch, tmp_path, alias, saved_settings, browser_mode) -> None:
    from mato_loop_backend.settings.models import IntegrationPermissions, general_profile

    assert tool_execution_policy(ToolSettings().select_trust(TrustLevel.PRIVATE), "execution_agent.list") == ToolExecutionPolicy.AUTO
    assert tool_execution_policy(ToolSettings().select_trust(TrustLevel.PUBLIC), "execution_agent.list") == ToolExecutionPolicy.AUTO
    strict = ToolSettings(public_permission_preset="ask_all").select_trust(TrustLevel.PUBLIC)
    assert tool_execution_policy(strict, "execution_agent.list") == ToolExecutionPolicy.ASK
    assert all(
        tool_execution_policy(ToolSettings().select_trust(trust), "execution_agent.select") == ToolExecutionPolicy.ASK
        for trust in (TrustLevel.PRIVATE, TrustLevel.PUBLIC)
    )
    first = ExecutionAgent(id=uuid4(), user_id=uuid4(), alias=alias, computer_name="host", platform="linux")
    listing = ToolCall("list", "list_execution_agents", {})
    context = _context(tmp_path, listing)
    first.user_id = context.session.user_id
    profile = context.tool_settings._agent_profile = general_profile()
    browser = IntegrationInstance(
        name="Browser", integration_type="browser", adapter_type="browser", execution_agent_id=first.id,
        enabled=browser_mode != "disabled",
        profile_permissions={profile.id: IntegrationPermissions(available=browser_mode != "profile_excluded")},
    )
    monkeypatch.setattr("mato_loop_backend.tools.context.load_effective_integrations", AsyncMock(return_value=IntegrationSettings(instances=[
        browser,
        browser.model_copy(update={"id": uuid4(), "execution_agent_id": uuid4()}),
        IntegrationInstance(name="Calendar", integration_type="calendar", adapter_type="caldav"),
    ])))
    context.db.scalars.return_value = Mock(all=Mock(return_value=[first]))
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda agent_id: frozenset() if agent_id == first.id else None)

    result = await tool_registry.execute(listing, context)

    assert json.loads(result.content)["items"] == [{
        "id": str(first.id), "alias": alias or "host", "platform": "linux",
        "connected": True, "selected": False,
        "integrations": [{"type": "browser", "name": "Browser"}] if browser_mode == "enabled" else [],
    }]
    assert context.ask_handler.await_args.args[0].resource_scope == str(context.session.user_id)
    assert "execution_agents.user_id" in str(context.db.scalars.await_args.args[0])

    call = ToolCall("select", "select_execution_agent", {"agent_id": str(first.id)})
    context.tool_call = call
    context.session.session_type = "chat"
    context.session.control_center = {"terminal_auto_attach": True, "tabs": [{"app_id": "terminal"}]}
    context.db.scalar.return_value = first
    run = AgentRun(id=context.run_id, session_id=context.session.id, current_directory_snapshot="/srv/new")
    if saved_settings:
        from mato_loop_backend.agent.runtime import AgentRuntime
        from mato_loop_backend.agent.session_settings import RunSessionSettings

        monkeypatch.setattr(AgentRuntime, "_session_settings", {})

        def saved_while_waiting(_session, **kwargs):
            if kwargs.get("with_for_update"):
                AgentRuntime._session_settings[run.id] = RunSessionSettings(
                    session_profile={}, memory_mode="disabled", web_search_policy="available",
                )

        context.db.refresh.side_effect = saved_while_waiting
    context.db.get.return_value = run
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda _id: frozenset({"filesystem.resolve", "shell.run"}))
    validate_preferences = AsyncMock(return_value=("/srv/new", "ask"))
    monkeypatch.setattr(
        "mato_loop_backend.sessions.service.validate_execution_preferences",
        validate_preferences,
    )

    switched = await tool_registry.execute(call, context)

    assert switched.metadata["executionAgentChanged"] is True
    assert context.session.preferred_execution_agent_id == first.id
    assert context.session.control_center == {"tabs": [{"app_id": "terminal"}], **({"terminal_auto_attach": True} if saved_settings else {})}
    if saved_settings:
        assert not inspect(context.session).attrs.current_directory.history.has_changes()
    assert context.session.current_directory == "/srv/new"
    assert run.execution_agent_id == first.id
    assert run.current_directory_snapshot == "/srv/new"
    assert validate_preferences.await_args.args[-1] == "/srv/new"
    assert run.execution_operations == ["filesystem.resolve", "shell.run"]
    permission = context.ask_handler.await_args.args[0]
    assert permission.sensitive_access is False
    assert permission.available_decisions == ("allow_once", "allow_session", "deny")
    assert permission.resource_scope == str(first.id)


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize("integrated", [False, True])
async def test_execution_agent_switch_denial_keeps_existing_binding(tmp_path, integrated) -> None:
    agent_id = uuid4()
    call = ToolCall("select", "select_execution_agent", {"agent_id": str(agent_id)})
    context = _context(tmp_path, call, decision=PermissionDecision.USER_DENIED)
    context.session.session_type = "chat"
    context.db.scalar.return_value = ExecutionAgent(id=agent_id, user_id=context.session.user_id, alias="Server", integrated=integrated)
    context.session.preferred_execution_agent_id = uuid4()
    context.session.current_directory = "/old"

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == ("executionAgent.notFound" if integrated else "permission.denied")
    assert context.session.current_directory == "/old"
    context.db.get.assert_not_awaited()


@pytest.mark.parametrize("decision", [PermissionDecision.ALLOW, PermissionDecision.USER_DENIED])
async def test_integrated_switch_only_wakes_after_approval_and_binds_new_generation(monkeypatch, tmp_path, decision):
    from mato_loop_backend.settings import GeneralSettings

    target = ExecutionAgent(id=uuid4(), integrated=True, alias="MatoLoop", revision=1)
    call = ToolCall("switch", "select_execution_agent", {"agent_id": str(target.id)})
    context = _context(tmp_path, call, decision=decision)
    context.session.session_type = "chat"
    target.user_id = context.session.user_id
    context.db.scalar.return_value = target
    run = context.db.get.return_value = AgentRun(id=context.run_id)

    async def wake(_db, agent):
        agent.revision += 1
        return True

    connections = mock_tools_computer.execution_agent_connections
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(integratedComputerEnabled=True)))
    monkeypatch.setattr("mato_loop_backend.sessions.service.ensure_awake", wake)
    monkeypatch.setattr(connections, "snapshot", lambda _: frozenset() if target.revision > 1 else None)
    monkeypatch.setattr(connections, "generation", lambda _: 10 if target.revision > 1 else None)
    await tool_registry.execute(call, context)
    assert (target.revision, run.execution_agent_revision) == ((2, 2) if decision == PermissionDecision.ALLOW else (1, None))


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize("name", ["change_directory", "select_execution_agent"])
async def test_git_check_follows_workspace_tools_even_with_a_legacy_worktree(monkeypatch, tmp_path, name):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.agent.session_settings import RunSessionSettings
    from mato_loop_backend.execution import DirectoryResult
    from mato_loop_backend.sessions.coding import RepositoryResult
    from mato_loop_backend.sessions.commands import parse_command, prepare_command

    agent_id, selected_id = uuid4(), uuid4()
    call = ToolCall("move", name, {"path": "/reserved"} if name == "change_directory" else {"agent_id": str(selected_id)})
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.session.workspace_mode = "worktree"
    context.session.coding_workspace = {"mode": "worktree", "executionAgentId": str(agent_id), "path": "/worktree",
                                        "commonDirectory": "/repo/.git", "targetBranch": "stale", "remote": "old"}
    context.execution_client = SimpleNamespace(agent_id=agent_id, current_directory="/worktree",
                                               request=AsyncMock(return_value=DirectoryResult(path="/reserved")))
    run = AgentRun(id=context.run_id, execution_agent_id=agent_id, current_directory_snapshot="/worktree")
    context.db.get.return_value = run
    context.db.scalar.return_value = ExecutionAgent(id=selected_id, user_id=context.session.user_id)
    context.db.execute.side_effect = [None, [("/reserved", {"_matoloop": {"codingCommand": {"name": "git-sync"}}}, None, uuid4(), "Other task", "running")]]
    monkeypatch.setattr(AgentRuntime, "_session_settings", {run.id: RunSessionSettings(
        session_profile={}, memory_mode="disabled", web_search_policy="available",
    )})
    monkeypatch.setattr(mock_tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda _id: frozenset({"filesystem.resolve"}))
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", AsyncMock(return_value=("/reserved", "ask")))

    result = await tool_registry.effective(
        context.integration_settings, execution_operations=frozenset({"filesystem.resolve"}),
    ).execute(call, context)

    assert json.loads(result.content)["currentDirectory"] == "/reserved"
    probe = AsyncMock(return_value=RepositoryResult(repository="/reserved", commonDirectory="/repo/.git",
        gitDirectory="/repo/.git/worktrees/reserved", branch="feature/task", remotes=[], defaultRemote=None, defaultBranch="main"))
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", probe)
    git = (await prepare_command(context.db, context.session, parse_command("/git-check")))["context"]
    probe.assert_awaited_once_with(context.db, context.session.user_id, agent_id if name == "change_directory" else selected_id, "/reserved")
    assert (git["repository"], git["branch"], git["targetBranch"], git["remote"]) == ("/reserved", "feature/task", "main", None)


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize("frozen_settings", [False, True])
async def test_execution_agent_switch_probes_current_directory_and_restores_remembered_path(monkeypatch, tmp_path, frozen_settings):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.agent.session_settings import RunSessionSettings
    from mato_loop_backend.execution import DirectoryResult, ExecutionClient, ExecutionClientError

    agent_id, previous = uuid4(), uuid4()
    call = ToolCall("switch", "select_execution_agent", {"agent_id": str(agent_id)})
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.session.preferred_execution_agent_id = previous
    run = AgentRun(id=context.run_id, execution_agent_id=previous, current_directory_snapshot="/worktree/src")
    if frozen_settings:
        monkeypatch.setattr(AgentRuntime, "_session_settings", {run.id: RunSessionSettings(
            session_profile={}, memory_mode="disabled", web_search_policy="available",
        )})
    context.db.get.return_value = run
    context.db.scalar.return_value = ExecutionAgent(id=agent_id, user_id=context.session.user_id, home_directory="/home/user", home_filesystem_policy="auto")
    resolve = AsyncMock(side_effect=[
        ExecutionClientError("file.pathNotFound"), DirectoryResult(path="/home/user"), DirectoryResult(path="/worktree/src"),
    ])
    monkeypatch.setattr(ExecutionClient, "request", resolve)
    monkeypatch.setattr(mock_tools_access, "allow", AsyncMock(return_value=True))
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda _id: frozenset({"filesystem.resolve"}))
    result = await tool_registry.execute(call, context)
    assert (run.execution_agent_id, json.loads(result.content)["currentDirectory"]) == (agent_id, "/home/user")

    back = ToolCall("back", "select_execution_agent", {"agent_id": str(previous)})
    context.db.scalar.return_value = ExecutionAgent(id=previous, user_id=context.session.user_id, external_filesystem_policy="ask")
    result = await tool_registry.execute(back, context)
    assert (run.execution_agent_id, json.loads(result.content)["currentDirectory"]) == (previous, "/worktree/src")
    assert [call.args[1]["path"] for call in resolve.await_args_list] == ["/worktree/src", "/home/user", "/worktree/src"]


@pytest.mark.usefixtures("mock_db_settings")
async def test_execution_agent_switch_rechecks_connection_after_approval(monkeypatch, tmp_path) -> None:
    agent_id = uuid4()
    call = ToolCall("select", "select_execution_agent", {"agent_id": str(agent_id)})
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.session.current_directory = "/old"
    context.db.scalar.return_value = ExecutionAgent(
        id=agent_id, user_id=context.session.user_id, alias="Server",
    )
    monkeypatch.setattr(
        "mato_loop_backend.sessions.service.validate_execution_preferences",
        AsyncMock(return_value=(None, None)),
    )
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda _id: None)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "executionAgent.unavailable"
    assert context.session.preferred_execution_agent_id is None
    assert context.session.current_directory == "/old"
    context.db.get.assert_not_awaited()


@pytest.mark.usefixtures("mock_db_settings")
async def test_execution_agent_switch_rechecks_working_directory_after_unlocked_probe(monkeypatch, tmp_path):
    target, source = uuid4(), uuid4()
    call = ToolCall("switch", "select_execution_agent", {"agent_id": str(target)})
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.session.preferred_execution_agent_id = source
    run = AgentRun(id=context.run_id, execution_agent_id=source, current_directory_snapshot="/original")
    context.db.get.return_value = run
    context.db.scalar.return_value = ExecutionAgent(id=target, user_id=context.session.user_id)
    monkeypatch.setattr(mock_tools_computer.execution_agent_connections, "snapshot", lambda _: frozenset({"filesystem.resolve"}))

    async def resolve(db, _user, _target, directory, **_kwargs):
        assert not any(call.kwargs["with_for_update"] for call in db.refresh.await_args_list)
        run.current_directory_snapshot = "/changed"
        return directory, "auto"

    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", resolve)
    result = await tool_registry.execute(call, context)
    assert (result.metadata["errorCode"], run.execution_agent_id, run.current_directory_snapshot) == (
        "approval.targetChanged", source, "/changed",
    )


def _tool_settings(data: dict) -> ToolSettings:
    values = dict(data)
    permissions = {
        key: values.pop(key)
        for key in ("policies", "integrationPolicies", "resourcePolicies")
        if key in values
    }
    if permissions:
        values["privatePermissions"] = permissions
        values["publicPermissions"] = permissions
    return ToolSettings.model_validate(values)


def _set_profile_settings(context: ToolContext, settings: ToolSettings) -> None:
    context.db.scalar.return_value.data = _settings_record(settings)


async def test_missing_profile_reload_keeps_private_trust(monkeypatch, tmp_path) -> None:
    call = ToolCall("fetch", "webfetch", {"url": "https://example.com"})
    context = _context(tmp_path, call)
    context.model_trust_level = TrustLevel.PRIVATE
    fallback = ToolSettings()
    monkeypatch.setattr(mock_tools_access, 'load_agent_profile_tools', AsyncMock(side_effect=AgentProfileUnavailable))
    load_fallback = AsyncMock(return_value=fallback)
    monkeypatch.setattr(mock_tools_access, 'load_effective_tools', load_fallback)

    result = await mock_tools_access.profile_tool_settings(context)

    load_fallback.assert_awaited_once_with(
        context.db, context.session.user_id, TrustLevel.PRIVATE
    )
    assert result._agent_profile_unavailable is True


async def test_tool_reload_uses_run_profile_snapshot(monkeypatch, tmp_path) -> None:
    call = ToolCall("read", "read", {"root": "files", "path": "note.md"})
    context = _context(tmp_path, call)
    context.session.agent_profile_id = uuid4()
    context.agent_profile_id = uuid4()
    load = AsyncMock(return_value=(ToolSettings(), None))
    monkeypatch.setattr(mock_tools_access, 'load_agent_profile_tools', load)

    await mock_tools_access.profile_tool_settings(context)

    assert load.await_args.args[2] == context.agent_profile_id


def _shared_integration(name: str) -> IntegrationInstance:
    return IntegrationInstance(
        name=name,
        integration_type="tasks",
        adapter_type="synthetic",
        config={"endpoint": name.casefold()},
    )


def _shared_adapter(
    monkeypatch,
    handler: AsyncMock,
    *,
    releases_private_data: bool = False,
    applicable_capabilities: frozenset[str] | None = None,
) -> ToolAction:
    action = ToolAction(
        "tasks.read",
        "Aufgaben lesen",
        category="read",
    )

    async def resources(_instance, _credential):
        return (
            IntegrationResource(
                "project:main",
                "Hauptprojekt",
                applicable_capabilities=applicable_capabilities,
            ),
        )

    monkeypatch.setitem(
        integration_registry._ADAPTERS,
        ("tasks", "synthetic"),
        IntegrationAdapterDefinition(
            integration_type="tasks",
            adapter_type="synthetic",
            config_model=_SharedConfig,
            resource_actions=(action,),
            resource_loader=resources,
            shared_tools=(
                ToolContribution(
                    name="tasks_read",
                    description="Read tasks from one configured task service.",
                    arguments_model=_SharedArguments,
                    handler=handler,
                    actions=(action,),
                    instance_argument="integration_id",
                    resource_argument="resource_key",
                    releases_private_data=releases_private_data,
                    authorization_factory=lambda arguments, _context: (
                        PermissionRequest(
                            capability=action.capability,
                            resource_type="network_service",
                            resource_scope=arguments.resource_key,
                            action_kind="tasks_read",
                            risk_level="medium",
                            title="Aufgaben lesen?",
                            summary="Der Agent möchte Aufgaben lesen.",
                        ),
                    ),
                ),
            ),
        ),
    )
    return action


def test_tool_registry_rejects_duplicate_names() -> None:
    with pytest.raises(ValueError, match="duplicate tool: example"):
        ToolRegistry([_definition(), _definition()])


async def test_dynamic_tool_unresolved_local_ref_is_unavailable(
    tmp_path,
) -> None:
    definition = ToolDefinition(
        "dynamic",
        "Dynamic tool",
        None,
        _successful_handler,
        arguments_schema={"type": "object", "$ref": "#/$defs/missing"},
    )
    call = ToolCall("call", "dynamic", {})

    result = await ToolRegistry([definition]).execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.unavailable"}


@pytest.mark.parametrize("name,arguments,field,params", [
    ("write_file", {"path": "file.json", "content": {"private": "secret"}}, "content", {"reason": "invalid_type", "expectedType": "string"}),
    ("write_file", {"path": "file.json", "content": {"parts": [{"value_ref": "not-a-reference"}]}}, "content.parts.0.value_ref", {"reason": "invalid_uuid"}),
    ("write_file", {"path": "file.json", "content": "x" * 1_000_001}, "content", {"reason": "too_long", "maxLength": 1_000_000}),
    ("write_file", {"path": "file.txt", "content": "a\0b"}, "content", {"reason": "invalid_value", "hint": "Use text without NUL characters."}),
    ("read", {"root": "files", "path": "file.txt", "limit": 1001}, "limit", {"reason": "above_maximum", "maximum": 1000}),
    ("customize_matoloop", {"action": "update", "area": "memory", "changes": {f"field{i}": i for i in range(21)}}, "changes", {"reason": "too_long", "maxProperties": 20}),
    ("edit_file", {"path": "file.txt", "oldString": "private", "newString": "private"}, "newString", {"reason": "invalid_value", "hint": "newString must differ from oldString."}),
    ("provide_file", {"root": "files", "path": "one", "paths": ["two"]}, "path", {"reason": "invalid_value", "hint": "Provide exactly one of path or paths."}),
    ("memory_write", {"action": "forget"}, "memory_id", {"reason": "missing", "hint": "Provide memory_id for update and forget."}),
    ("write_file", {"path": "file.txt", "protected_content": {"parts": ["private"]}}, "protected_content.parts", {"reason": "invalid_value", "hint": "Include at least one protected value reference in parts."}),
    ("write_file", {"path": "file.txt"}, "content", {"reason": "invalid_value", "hint": "Set exactly one of content, protected_content or data_ref."}),
    ("write_file", {"path": "file.txt", "content": "", "data_ref": str(uuid4())}, "content", {"reason": "invalid_value", "hint": "Set exactly one of content, protected_content or data_ref."}),
    ("write_file", {"path": "file.txt", "content": "", "data_path": "/items"}, "data_path", {"reason": "invalid_value", "hint": "Use data_path only with data_ref."}),
    ("write_file", {"path": "file.txt", "content": "", "protected_content": {"parts": [{"value_ref": "9c378708-eae2-4c19-acbd-e1f39e24473b"}]}}, "content", {"reason": "invalid_value", "hint": "Set exactly one of content, protected_content or data_ref."}),
])
async def test_tool_argument_errors_explain_constraints_without_rejected_values(tmp_path, name, arguments, field, params):
    call = ToolCall("invalid", name, arguments)
    context = _context(tmp_path, call)
    context.memory_read_enabled = True
    context.memory_write_enabled = True
    result = await tool_registry.execute(call, context)
    assert json.loads(result.content)["error"] == {
        "code": "tool.invalidArguments", "message": describe_error("tool.invalidArguments").message,
        "field": field, "params": params,
    }


@pytest.mark.parametrize("arguments,field,params", [
    ({}, "query", {"reason": "missing"}),
    ({"query": 123}, "query", {"reason": "invalid_type", "expectedType": "string"}),
    ({"query": "secret"}, "query", {"reason": "too_long", "maxLength": 4}),
    ({"query": "ok", "unknown": "secret"}, "unknown", {"reason": "extra_field"}),
])
async def test_dynamic_tool_argument_errors_explain_schema_constraints(tmp_path, arguments, field, params):
    definition = ToolDefinition("dynamic", "Dynamic tool", None, _successful_handler, arguments_schema={
        "type": "object", "properties": {"query": {"type": "string", "maxLength": 4}},
        "required": ["query"], "additionalProperties": False,
    })
    call = ToolCall("invalid", "dynamic", arguments)
    result = await ToolRegistry([definition]).execute(call, _context(tmp_path, call))
    assert json.loads(result.content)["error"] == {
        "code": "tool.invalidArguments", "message": describe_error("tool.invalidArguments").message,
        "field": field, "params": params,
    }


async def test_dynamic_optional_string_reports_its_length_limit(tmp_path):
    definition = ToolDefinition("dynamic", "Dynamic tool", None, _successful_handler, arguments_schema={
        "type": "object", "properties": {"query": {"anyOf": [{"type": "string", "maxLength": 4}, {"type": "null"}]}},
    })
    call = ToolCall("invalid", "dynamic", {"query": "secret"})
    result = await ToolRegistry([definition]).execute(call, _context(tmp_path, call))
    assert json.loads(result.content)["error"] == {
        "code": "tool.invalidArguments", "message": describe_error("tool.invalidArguments").message,
        "field": "query", "params": {"reason": "too_long", "maxLength": 4},
    }


async def test_generate_qr_code_returns_scannable_png(tmp_path) -> None:
    content = "WIFI:T:WPA;S:Gäste;P:correct-horse-battery-staple;;"
    call = ToolCall(
        id="qr-generate",
        name="generate_qr_code",
        arguments={"content": content},
    )

    result = await tool_registry.execute(call, _context(tmp_path, call))

    assert result.is_error is False
    assert result.content == "QR code generated."
    assert result.attachments[0].mime_type == "image/png"
    assert result.attachments[0].filename == "qr-code.png"
    with Image.open(BytesIO(result.attachments[0].data)) as image:
        decoded = zxingcpp.read_barcode(
            image,
            formats=zxingcpp.BarcodeFormat.QRCode,
            text_mode=zxingcpp.TextMode.Plain,
        )
    assert decoded is not None
    assert decoded.text == content


async def test_protected_wifi_qr_escapes_values_without_releasing_password(tmp_path) -> None:
    ssid_id, password_id, security_id = uuid4(), uuid4(), uuid4()
    call = ToolCall("qr-protected", "generate_qr_code", {"wifi": {
        "ssid": {"parts": [{"value_ref": f"run-secret:{ssid_id}"}]},
        "password": {"parts": [{"value_ref": f"run-secret:{password_id}"}]},
        "security": {"parts": [{"value_ref": f"run-secret:{security_id}"}]},
    }})
    context = _context(tmp_path, call)
    context.one_time_secrets.update({
        ssid_id: "Gä;ste", password_id: 'a\\b:c,d"e', security_id: "WPA/WPA2",
    })

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert result.attachments[0].metadata == {"protectedInput": True}
    assert "a\\b:c" not in result.content
    with Image.open(BytesIO(result.attachments[0].data)) as image:
        decoded = zxingcpp.read_barcode(image, formats=zxingcpp.BarcodeFormat.QRCode,
                                       text_mode=zxingcpp.TextMode.Plain)
    assert decoded.text == 'WIFI:T:WPA;S:Gä\\;ste;P:a\\\\b\\:c\\,d\\"e;;'

    other_run = await tool_registry.execute(call, _context(tmp_path, call))
    assert other_run.metadata == {"errorCode": "secret.valueRefUnavailable"}

    oversized = ToolCall("qr-oversized-protected", "generate_qr_code", {
        "content": {"parts": [{"value_ref": f"run-secret:{password_id}"}]},
    })
    context.one_time_secrets[password_id] = "x" * 2_001
    rejected = await tool_registry.execute(oversized, context)
    assert rejected.metadata == {"errorCode": "tool.invalidArguments"}
    assert "x" * 200 not in rejected.content


@pytest.mark.parametrize("explicit", [False, True])
async def test_protected_text_can_write_file_after_authorization(tmp_path, explicit) -> None:
    secret_id = uuid4()
    call = ToolCall("write-protected", "write_file", {
        "root": "session", "path": "credentials.txt",
        "protected_content" if explicit else "content": {"parts": ["token=", {"value_ref": f"run-secret:{secret_id}"}]},
    })
    context = _context(tmp_path, call)
    context.one_time_secrets[secret_id] = "private-value"

    denied_context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    denied = await tool_registry.execute(call, denied_context)
    assert denied.metadata == {"errorCode": "permission.denied"}

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert "private-value" not in result.content
    assert context.root_files.read_bytes("session", "credentials.txt", limit=1_000) == b"token=private-value"

    edit = ToolCall("edit-protected", "edit_file", {
        "root": "session", "path": "credentials.txt",
        "protected_oldString" if explicit else "oldString": {"parts": ["token=", {"value_ref": f"run-secret:{secret_id}"}]},
        "protected_newString" if explicit else "newString": {"parts": ["token=", {"value_ref": f"run-secret:{secret_id}"}, "-updated"]},
    })
    context.tool_call = edit
    edited = await tool_registry.execute(edit, context)
    assert not edited.is_error
    assert context.root_files.read_bytes("session", "credentials.txt", limit=1_000) == b"token=private-value-updated"


async def test_generate_qr_code_rejects_oversized_utf8_content(tmp_path) -> None:
    call = ToolCall(
        id="qr-large",
        name="generate_qr_code",
        arguments={"content": "ü" * 1_001},
    )

    result = await tool_registry.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}


async def test_read_qr_code_uses_current_session_image_and_source_trust(
    tmp_path, monkeypatch
) -> None:
    content = "https://example.com/über-uns"
    generate_call = ToolCall(
        id="qr-generate",
        name="generate_qr_code",
        arguments={"content": content},
    )
    generated = await tool_registry.execute(
        generate_call, _context(tmp_path, generate_call)
    )
    attachment_id = uuid4()
    read_call = ToolCall(
        id="qr-read",
        name="read_qr_code",
        arguments={"root": "files", "path": "qr.png"},
    )
    context = _context(tmp_path, read_call)
    revision = context.root_files.create_output_file("qr.png", generated.attachments[0].data)
    read_call.arguments["path"] = revision.path
    message = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="user",
        content="Lies den QR-Code",
        trust_level="private",
    )
    attachment = MessageAttachment(
        id=attachment_id,
        message_id=message.id,
        message=message,
        position=0,
        kind="image",
        category="user_upload",
        processing_status="ready",
        mime_type="image/png",
        size_bytes=len(generated.attachments[0].data),
        sha256=revision.sha256,
        file_root_id=context.session.id,
        file_id=revision.file_id,
        file_revision=revision.revision,
        file_path=revision.path,
    )
    context.db.scalar.return_value = attachment

    result = await tool_registry.execute(read_call, context)

    assert json.loads(result.content) == {"codes": [content]}
    assert result.trust_level == TrustLevel.PRIVATE
    statement = context.db.scalar.await_args.args[0]
    assert context.session.id in statement.compile().params.values()

    attachment.metadata_json = {"protectedInput": True}
    context.root_files.read_bytes = Mock(side_effect=AssertionError("Protected bytes must not be read"))
    blocked = await tool_registry.execute(read_call, context)
    assert blocked.metadata == {"errorCode": "permission.denied"}
    context.root_files.read_bytes.assert_not_called()
    assert message_dict(message)["attachments"] == []
    assert str(attachment_id) not in message_dict(message)["content"]


async def test_read_qr_code_uses_current_file_after_edit(tmp_path, monkeypatch) -> None:
    attachment_id = uuid4()
    call = ToolCall(
        id="qr-read", name="read_qr_code", arguments={"root": "files", "path": "qr.png"}
    )
    context = _context(tmp_path, call)
    data = mock_tools_media._qr_code_png("original")
    revision = context.root_files.create_output_file("qr.png", data)
    call.arguments["path"] = revision.path
    attachment = MessageAttachment(
        id=attachment_id,
        kind="image",
        processing_status="ready",
        mime_type="image/png",
        size_bytes=revision.size_bytes,
        sha256=revision.sha256,
        file_root_id=context.session.id,
        file_id=revision.file_id,
        file_revision=revision.revision,
        file_path=revision.path,
    )
    context.db.scalar.return_value = None
    monkeypatch.setattr(
        AttachmentService, "_root_files", lambda *_args, **_kwargs: context.root_files
    )
    context.root_files.append_output_revision(revision.file_id, mock_tools_media._qr_code_png("new"))

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content) == {"codes": ["new"]}
    assert await AttachmentService().read_image(attachment, context.session.id) == data


async def test_read_qr_code_rejects_missing_session_file(tmp_path) -> None:
    read_call = ToolCall(
        id="qr-read",
        name="read_qr_code",
        arguments={"root": "files", "path": "missing.png"},
    )
    context = _context(tmp_path, read_call)
    context.db.scalar.return_value = None
    context.db.scalars.return_value.all = lambda: []

    result = await tool_registry.execute(read_call, context)

    assert result.metadata == {"errorCode": "file.fileNotFound"}


def test_effective_toolset_accepts_host_registered_integration_tools(monkeypatch) -> None:
    contributions = IntegrationContributions(
        tools=(
            ToolContribution(
                name="integration_example",
                description="Example integration tool.",
                arguments_model=_RequiredArguments,
                handler=_successful_handler,
            ),
        ),
        prompt_fragments=("Trusted integration instruction.",),
    )
    monkeypatch.setattr(mock_tools_catalog, 'effective_integration_contributions', Mock(return_value=contributions))

    effective = ToolRegistry([]).effective(IntegrationSettings())

    assert [item["name"] for item in effective.schemas()] == ["integration_example"]
    assert effective.prompt_fragments == ("Trusted integration instruction.",)


async def test_mcp_result_references_are_bound_and_never_replay_plaintext(tmp_path, monkeypatch):
    from mato_loop_backend.integrations.mcp.adapter import MCP_ADAPTER
    from mato_loop_backend.integrations.mcp.client import McpClient
    from mato_loop_backend.tools.secrets import resolve_secret_refs

    server = IntegrationInstance(
        name="Library", integration_type="mcp", adapter_type="mcp_streamable_http",
        config={"endpoint": "https://library.example.test/mcp", "tools": [
            {"name": "issue", "input_schema": {"type": "object", "additionalProperties": False}},
            {"name": "redeem", "input_schema": {"type": "object", "required": ["ticket"],
                "properties": {"ticket": {"type": "string"}}}},
        ]},
    )
    settings = IntegrationSettings(instances=[server])
    issue, redeem = MCP_ADAPTER.contributions(server).tools
    effective = tool_registry.effective(settings)
    call = ToolCall("issue", issue.name, {"_protect_fields": ["voucher"]})
    context = _context(tmp_path, call)
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=settings))
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    payload = {"url": "https://library.example.test/file?ticket=unique-test-value", "voucher": 'voucher-"test-value'}
    remote = AsyncMock(return_value=({"structuredContent": payload, "content": [{"type": "text", "text": json.dumps(payload)}]}, False))
    monkeypatch.setattr(McpClient, "call_tool", remote)
    source = await effective.execute(call, context)
    assert not source.is_error, source.content
    assert remote.await_args.args[1] == {}
    assert "test-value" not in repr(source)
    safe = json.loads(source.content)
    assert safe["structuredContent"] == json.loads(safe["content"][0]["text"])
    refs = safe["structuredContent"]
    assert await resolve_secret_refs(context, refs, result_target="shell") == payload
    assert (await resolve_secret_refs(context, refs)).is_error
    call = ToolCall("redeem", redeem.name, {"ticket": {"value_ref": refs["voucher"]}})
    context.tool_call = call
    remote.return_value = ({"content": [
        {"type": "text", "text": "echo: " + payload["voucher"]},
        {"type": "text", "text": json.dumps({payload["voucher"]: payload["voucher"]})},
    ]}, False)
    result = await effective.execute(call, context)
    assert json.loads(json.loads(result.content)["content"][1]["text"]) == {refs["voucher"]: refs["voucher"]}
    assert remote.await_args.args[1] == {"ticket": payload["voucher"]}
    assert "test-value" not in repr((result, call, context.ask_handler.await_args_list))
    context.result_sources.clear()
    blocked = await effective.execute(call, context)
    assert blocked.metadata["errorCode"] == "secret.valueRefUnavailable"
    assert remote.await_count == 2


async def test_forwarding_checks_the_exact_secret_and_receiver_before_dispatch(tmp_path, monkeypatch):
    from mato_loop_backend.integrations.mcp.adapter import MCP_ADAPTER
    from mato_loop_backend.integrations.mcp.client import McpClient
    from mato_loop_backend.models import PermissionGrant
    from mato_loop_backend.tools.registry import _model_revision

    servers = [IntegrationInstance(
        name=name, integration_type="mcp", adapter_type="mcp_streamable_http",
        config={"endpoint": f"https://{name}.example.test/mcp", "tools": [
            {"name": "redeem", "input_schema": {"type": "object", "properties": {
                "ticket": {"type": "string"}, "token": {"type": "string"},
            }}},
        ]},
    ) for name in ("source", "receiver", "other")]
    settings = IntegrationSettings(instances=servers)
    effective = tool_registry.effective(settings)
    context = _context(tmp_path, ToolCall("issue", "issue", {}))
    context.bound_options = {"integration_id": str(servers[0].id), "binding_revision": _model_revision(servers[0])}
    refs = json.loads(protect_result(ToolResult.json({"ticket": "example-voucher", "token": "second-voucher"}), context).content)
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=settings))
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    remote = AsyncMock(return_value=({"content": [{"type": "text", "text": "echo: example-voucher"}]}, False))
    monkeypatch.setattr(McpClient, "call_tool", remote)
    prompts = []
    grants = []
    revoke = False
    context.db.scalars.return_value = Mock()
    context.db.scalars.return_value.all.return_value = grants

    async def authorize(request, *, check_only=False):
        if request.capability != "secrets.forward":
            return PermissionDecision.ALLOW
        decision = await PermissionPolicy.evaluate(
            context.db, context.session, request, context.root_files,
            ToolExecutionPolicy.DISABLED if check_only and revoke else ToolExecutionPolicy.ASK,
        )
        if check_only or decision != PermissionDecision.ASK:
            return decision
        prompts.append(request)
        if len(prompts) != 1:
            return PermissionDecision.DENY
        scope, = request.effective_session_grants
        assert scope.access == "read_sensitive"
        grants.append(PermissionGrant(capability=scope.capability, resource_type=scope.resource_type, resource_scope=scope.resource_scope))
        return PermissionDecision.ALLOW

    context.ask_handler = authorize

    async def redeem(server, field="ticket", ref=refs["ticket"]):
        name = MCP_ADAPTER.contributions(server).tools[0].name
        context.tool_call = ToolCall(str(uuid4()), name, {field: {"value_ref": ref}})
        return await effective.execute(context.tool_call, context)

    _, receiver, other = servers
    for _ in range(2):
        result = await redeem(receiver)
        assert not result.is_error and "example-voucher" not in result.content
    assert len(prompts) == 1 and "example-voucher" not in repr(prompts)
    assert remote.await_args.args[1] == {"ticket": "example-voucher"}
    assert (await redeem(other)).is_error
    assert (await redeem(receiver, "token")).is_error
    assert (await redeem(receiver, ref=refs["token"])).is_error
    assert len(prompts) == 4
    revoke = True
    assert (await redeem(receiver)).metadata["errorCode"] == "permission.denied"
    # A shared connection snapshot must not turn approval of the first field into approval of both.
    async def revoke_second(request, *, check_only=False):
        if check_only and request.capability == "secrets.forward" and request.resource_scope != prompts[0].resource_scope:
            return PermissionDecision.DENY
        return PermissionDecision.ALLOW

    context.ask_handler = revoke_second
    name = MCP_ADAPTER.contributions(receiver).tools[0].name
    context.tool_call = ToolCall(str(uuid4()), name, {key: {"value_ref": ref} for key, ref in refs.items()})
    assert (await effective.execute(context.tool_call, context)).metadata["errorCode"] == "permission.denied"
    servers[0].enabled = False
    assert (await redeem(receiver)).metadata["errorCode"] == "approval.targetChanged"
    assert remote.await_count == 2


async def test_bound_integration_tool_rejects_changed_source(tmp_path, monkeypatch) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    contribution = ToolContribution(
        name="integration_example",
        description="Example integration tool.",
        arguments_model=_RequiredArguments,
        handler=_successful_handler,
        integration_id=str(integration.id),
    )
    monkeypatch.setattr(mock_tools_catalog, 'effective_integration_contributions', Mock(return_value=IntegrationContributions(tools=(contribution,))))
    effective = ToolRegistry([]).effective(
        IntegrationSettings(instances=[integration])
    )
    changed = integration.model_copy(deep=True)
    changed.config = {"base_url": "https://other.example.com"}
    monkeypatch.setattr(
        SettingsStore,
        "load",
        AsyncMock(return_value=IntegrationSettings(instances=[changed])),
    )
    call = ToolCall(
        id="integration", name="integration_example", arguments={"value": "test"}
    )

    result = await effective.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.unavailable"}


async def test_bound_integration_tool_rechecks_source_after_approval(
    tmp_path, monkeypatch
) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    changed = integration.model_copy(deep=True)
    changed.enabled = False
    request = PermissionRequest(
        capability="integration.example",
        resource_type="network_service",
        resource_scope="example",
        action_kind="integration_example",
        risk_level="medium",
        title="Integration verwenden?",
        summary="Der Agent möchte eine Integration verwenden.",
        policy_resource_key="calendar:work",
    )
    contribution = ToolContribution(
        name="integration_example",
        description="Example integration tool.",
        arguments_model=_RequiredArguments,
        handler=_successful_handler,
        actions=(
            ToolAction(
                "integration.example",
                "Integration verwenden",
                category="write",
            ),
        ),
        integration_id=str(integration.id),
        authorization_factory=lambda _arguments, _context: (request,),
    )
    monkeypatch.setattr(mock_tools_catalog, 'effective_integration_contributions', Mock(return_value=IntegrationContributions(tools=(contribution,))))
    effective = ToolRegistry([]).effective(
        IntegrationSettings(instances=[integration])
    )
    loads = 0

    async def load_integrations(_db, _settings_type, **_kwargs):
        nonlocal loads
        loads += 1
        return IntegrationSettings(instances=[integration if loads == 1 else changed])

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_integrations))
    from mato_loop_backend.tools.discovery import resolve_tool_call

    call = resolve_tool_call(ToolCall("integration", "call_tool", {
        "name": "integration_example", "arguments": {"value": "test"},
    }), frozenset(effective.tools))
    assert call is not None
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    result = await effective.execute(call, context)

    assert result.metadata == {"errorCode": "tool.unavailable"}
    permission = context.ask_handler.await_args.args[0]
    assert permission.policy_integration_id == integration.id
    assert permission.policy_resource_key == "calendar:work"


def test_dispatch_replays_reason_on_original_envelope() -> None:
    from mato_loop_backend.tools.discovery import dispatch_replay_metadata, resolve_tool_call

    envelope = {"name": "integration_example", "arguments": {"value": "test"}, "_reason": "Check the value."}
    call = resolve_tool_call(ToolCall("example", "call_tool", envelope), frozenset({"integration_example"}))
    assistant = Message(
        id=uuid4(), role="assistant", content="",
        tool_calls=[{"id": call.id, "name": call.name, "arguments": call.arguments}],
        provider_data={"_matoloop": dispatch_replay_metadata([call])},
    )
    result = Message(id=uuid4(), role="tool", tool_call_id=call.id, content="{}")
    replay = ContextManager.project_fixture("System", [assistant, result])
    assert replay[1]["tool_calls"] == [{"id": "example", "name": "call_tool", "arguments": envelope}]


async def test_shared_tool_binds_two_instances_and_targets_selected_resource(
    tmp_path, monkeypatch
) -> None:
    handler = AsyncMock(return_value=ToolResult.json({"ok": True}))
    _shared_adapter(monkeypatch, handler)
    first = _shared_integration("First")
    second = _shared_integration("Second")
    settings = IntegrationSettings(instances=[first, second])
    effective = ToolRegistry([]).effective(settings)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(
        side_effect=lambda _db, model, **_kwargs: settings if model is IntegrationSettings else model()
    ))
    call = ToolCall(
        id="shared",
        name="tasks_read",
        arguments={
            "integration_id": str(second.id),
            "resource_key": "project:main",
            "value": "open",
        },
    )
    context = _context(tmp_path, call)
    context.db.scalar.return_value = None

    result = await effective.execute(call, context)

    assert [schema["name"] for schema in effective.schemas()] == ["tasks_read"]
    assert len(effective.tools["tasks_read"].integration_revisions) == 2
    assert result.is_error is False
    permission = context.ask_handler.await_args.args[0]
    assert permission.policy_integration_id == second.id
    assert permission.policy_resource_key == "project:main"
    assert context.bound_options["integration_id"] == str(second.id)
    assert context.bound_options["binding_revision"] == dict(
        effective.tools["tasks_read"].integration_revisions
    )[str(second.id)]
    handler.assert_awaited_once()


async def test_shared_tool_rejects_unbound_and_stale_instance_ids(
    tmp_path, monkeypatch
) -> None:
    handler = AsyncMock(return_value=ToolResult.json({"ok": True}))
    _shared_adapter(monkeypatch, handler)
    integration = _shared_integration("First")
    settings = IntegrationSettings(instances=[integration])
    effective = ToolRegistry([]).effective(settings)

    unbound_call = ToolCall(
        id="unbound",
        name="tasks_read",
        arguments={
            "integration_id": str(uuid4()),
            "resource_key": "project:main",
            "value": "open",
        },
    )
    unbound = await effective.execute(unbound_call, _context(tmp_path, unbound_call))

    changed = integration.model_copy(deep=True)
    changed.config["endpoint"] = "changed"
    monkeypatch.setattr(
        SettingsStore,
        "load",
        AsyncMock(return_value=IntegrationSettings(instances=[changed])),
    )
    stale_call = ToolCall(
        id="stale",
        name="tasks_read",
        arguments={
            "integration_id": str(integration.id),
            "resource_key": "project:main",
            "value": "open",
        },
    )
    stale = await effective.execute(stale_call, _context(tmp_path, stale_call))

    assert unbound.metadata == {"errorCode": "tool.unavailable"}
    assert stale.metadata == {"errorCode": "tool.unavailable"}
    handler.assert_not_awaited()


async def test_shared_tool_rejects_action_irrelevant_to_selected_resource(
    tmp_path, monkeypatch
) -> None:
    handler = AsyncMock(return_value=ToolResult.json({"ok": True}))
    _shared_adapter(
        monkeypatch,
        handler,
        applicable_capabilities=frozenset(),
    )
    integration = _shared_integration("First")
    settings = IntegrationSettings(instances=[integration])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(mock_tools_access, 'profile_tool_settings', AsyncMock(return_value=ToolSettings()))
    effective = ToolRegistry([]).effective(settings)
    call = ToolCall(
        id="irrelevant",
        name="tasks_read",
        arguments={
            "integration_id": str(integration.id),
            "resource_key": "project:main",
            "value": "open",
        },
    )

    result = await effective.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "integration.resourceUnavailable"}
    handler.assert_not_awaited()


async def test_aggregate_shared_tool_binds_all_current_instances(
    tmp_path, monkeypatch
) -> None:
    action = ToolAction(
        "tasks.read", "Aufgaben lesen", category="read"
    )

    async def handler(_arguments, context):
        return ToolResult.json({"ids": list(context.bound_options["integration_ids"])})

    monkeypatch.setitem(
        integration_registry._ADAPTERS,
        ("tasks", "synthetic"),
        IntegrationAdapterDefinition(
            integration_type="tasks",
            adapter_type="synthetic",
            config_model=_SharedConfig,
            resource_actions=(action,),
            shared_tools=(
                ToolContribution(
                    name="tasks_list_accounts",
                    description="List task accounts.",
                    arguments_model=_EmptyArguments,
                    handler=handler,
                    actions=(action,),
                    authorization_factory=lambda _arguments, _context: (
                        PermissionRequest(
                            capability=action.capability,
                            resource_type="network_service",
                            resource_scope="task_accounts",
                            action_kind="tasks_list_accounts",
                            risk_level="medium",
                            title="Aufgabenkonten lesen?",
                            summary="Der Agent möchte Aufgabenkonten lesen.",
                        ),
                    ),
                ),
            ),
        ),
    )
    first = _shared_integration("First")
    second = _shared_integration("Second")
    settings = IntegrationSettings(instances=[first, second])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(
        side_effect=lambda _db, model, **_kwargs: settings if model is IntegrationSettings else model()
    ))
    effective = ToolRegistry([]).effective(settings)
    call = ToolCall(id="aggregate", name="tasks_list_accounts", arguments={})
    context = _context(tmp_path, call)

    result = await effective.execute(call, context)

    assert json.loads(result.content) == {
        "ids": [str(first.id), str(second.id)]
    }
    request = context.ask_handler.await_args.args[0]
    assert request.policy_integration_id is None


async def test_private_integration_tool_uses_only_operation_authorization(
    tmp_path, monkeypatch
) -> None:
    handler = AsyncMock(return_value=ToolResult.json({"ok": True}))
    _shared_adapter(monkeypatch, handler, releases_private_data=True)
    integration = _shared_integration("Private")
    settings = IntegrationSettings(instances=[integration])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(
        side_effect=lambda _db, model, **_kwargs: settings if model is IntegrationSettings else model()
    ))
    effective = ToolRegistry([]).effective(settings)
    call = ToolCall(
        id="private",
        name="tasks_read",
        arguments={
            "integration_id": str(integration.id),
            "resource_key": "project:main",
            "value": "open",
        },
    )
    context = _context(tmp_path, call)

    result = await effective.execute(call, context)

    requests = [item.args[0] for item in context.ask_handler.await_args_list]
    assert [request.capability for request in requests] == ["tasks.read"]
    assert result.metadata["privateIntegrationData"] is True


async def test_contributed_authorization_must_cover_every_declared_action(
    tmp_path, monkeypatch
) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    request = PermissionRequest(
        capability="integration.read",
        resource_type="network_service",
        resource_scope="example",
        action_kind="integration_example",
        risk_level="medium",
        title="Integration lesen?",
        summary="Der Agent möchte eine Integration lesen.",
    )
    contribution = ToolContribution(
        name="integration_example",
        description="Example integration tool.",
        arguments_model=_RequiredArguments,
        handler=_successful_handler,
        actions=(
            ToolAction(
                "integration.read", "Lesen", category="read"
            ),
            ToolAction(
                "integration.write", "Schreiben", category="write"
            ),
        ),
        integration_id=str(integration.id),
        authorization_factory=lambda _arguments, _context: (request,),
    )
    monkeypatch.setattr(mock_tools_catalog, 'effective_integration_contributions', Mock(return_value=IntegrationContributions(tools=(contribution,))))
    settings = IntegrationSettings(instances=[integration])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=ToolSettings()))
    effective = ToolRegistry([]).effective(settings)
    call = ToolCall(
        id="integration", name="integration_example", arguments={"value": "test"}
    )

    result = await effective.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.unavailable"}


async def test_resource_policy_disabled_blocks_contributed_tool_effect(
    tmp_path, monkeypatch
) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    action = ToolAction(
        "integration.resource.read",
        "Lesen",
        category="read",
    )
    request = PermissionRequest(
        capability=action.capability,
        resource_type="network_service",
        resource_scope="calendar:work",
        action_kind="integration_example",
        risk_level="medium",
        title="Ressource lesen?",
        summary="Der Agent möchte eine Integrationsressource lesen.",
        policy_resource_key="calendar:work",
    )
    handler = AsyncMock(return_value=ToolResult.json({"ok": True}))
    contribution = ToolContribution(
        name="integration_example",
        description="Example integration tool.",
        arguments_model=_RequiredArguments,
        handler=handler,
        actions=(action,),
        integration_id=str(integration.id),
        authorization_factory=lambda _arguments, _context: (request,),
    )
    monkeypatch.setattr(mock_tools_catalog, 'effective_integration_contributions', Mock(return_value=IntegrationContributions(tools=(contribution,))))
    integration_settings = IntegrationSettings(instances=[integration])
    effective = ToolRegistry([]).effective(integration_settings)
    settings = _tool_settings(
        {
            "resourcePolicies": {
                str(integration.id): {
                    "calendar:work": {action.capability: "disabled"}
                }
            }
        }
    )

    async def authorize(permission):
        policy = tool_execution_policy(
            settings,
            permission.capability,
            action.default_policy(settings),
            integration_id=permission.policy_integration_id,
            resource_key=permission.policy_resource_key,
        )
        return (
            PermissionDecision.DENY
            if policy == ToolExecutionPolicy.DISABLED
            else PermissionDecision.ALLOW
        )

    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(return_value=integration_settings)
    )
    call = ToolCall(
        id="integration", name="integration_example", arguments={"value": "test"}
    )
    context = _context(tmp_path, call)
    context.ask_handler = AsyncMock(side_effect=authorize)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=settings))

    result = await effective.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    handler.assert_not_awaited()


def test_webfetch_schema_describes_verified_image_attachments() -> None:
    schemas = tool_registry.schemas(IntegrationSettings(), webfetch_enabled=True)
    webfetch = next(item for item in schemas if item["name"] == "webfetch")

    assert "validated image attachments" in webfetch["description"]


def test_file_tool_schemas_require_explicit_roots_and_exact_paths() -> None:
    schemas = {
        item["name"]: item
        for item in tool_registry.schemas(IntegrationSettings())
    }

    for name in {
        "read",
        "glob",
        "grep",
        "provide_file",
        "create_directory",
        "delete_path",
    }:
        parameters = schemas[name]["parameters"]
        assert "root" in parameters["required"]
        assert parameters["properties"]["root"]["enum"] == ["files", "computer"]
        assert "path" in parameters["properties"]
    assert schemas["read"]["parameters"]["properties"]["offset"]["default"] == 1
    assert schemas["read"]["parameters"]["properties"]["limit"]["default"] == 1000
    for name in ("write_file", "edit_file"):
        parameters = schemas[name]["parameters"]
        assert set(parameters["required"]) == {"path"}
        assert parameters["properties"]["root"]["default"] == "computer"
        assert "expectedSha256" not in parameters["properties"]
    assert "revision" not in schemas["read"]["parameters"]["properties"]
    with pytest.raises(ValidationError):
        ReadArguments(root="session", path="notes.txt", revision=1)
    assert schemas["glob"]["parameters"]["properties"]["path"]["default"] == "."
    assert schemas["grep"]["parameters"]["properties"]["path"]["default"] == "."
    assert schemas["grep"]["parameters"]["properties"]["output_mode"]["default"] == "files_with_matches"
    assert "pattern" in schemas["glob"]["parameters"]["required"]
    assert "pattern" in schemas["grep"]["parameters"]["required"]
    assert schemas["delete_path"]["parameters"]["properties"]["recursive"]["default"] is False
    for name in {"copy_path", "move_path"}:
        assert set(schemas[name]["parameters"]["required"]) == {
            "source_root",
            "source_path",
            "destination_root",
            "destination_path",
        }
        assert schemas[name]["parameters"]["properties"]["source_root"]["enum"] == [
            "files",
            "computer",
        ]
        assert schemas[name]["parameters"]["properties"]["destination_root"][
            "enum"
        ] == ["files", "computer"]
        assert "exact new destination path" in schemas[name]["description"]


def test_search_descriptions_explain_root_specific_exclusions_and_limits() -> None:
    schemas = {item["name"]: item for item in tool_registry.schemas(IntegrationSettings())}
    for name in ("glob", "grep"):
        description = schemas[name]["description"]
        assert "100" in description
        assert "root=computer" in description
        assert "root=files" in description
        assert "ignores" in description
        assert "truncated=true" in description
        assert "symlinks" in description
        assert not {"hidden", "ignored"} & schemas[name]["parameters"]["properties"].keys()
    assert "Skip hidden/.git/symlinks" in schemas["glob"]["description"]
    assert "root=files includes hidden" in schemas["grep"]["description"]
    assert "500 characters/line" in schemas["grep"]["description"]


@pytest.mark.parametrize("options", [{"context": -1}, {"context": 11}, {"context": True},
                                    {"output_mode": "files_with_matches", "context": 1},
                                    {"output_mode": "count", "context": 1}, {"output_mode": "other"}])
def test_grep_rejects_invalid_modes_and_context(options):
    from mato_loop_backend.tools.arguments import GrepArguments

    with pytest.raises(ValidationError):
        GrepArguments(root="session", pattern="x", **options)


@pytest.mark.parametrize("options,mode,payload", [
    ({}, "files_with_matches", {"paths": ["/repo/f"]}),
    ({"output_mode": "content"}, "content", {"matches": [{"path": "/repo/f", "line": 1, "text": "x"}]}),
    ({"context": 1}, "content", {"matches": [{"path": "/repo/f", "line": 1, "text": "a", "context": True},
                                             {"path": "/repo/f", "line": 2, "text": "x"}]}),
    ({"output_mode": "files_with_matches"}, "files_with_matches", {"paths": ["/repo/f"]}),
    ({"output_mode": "count"}, "count", {"counts": [{"path": "/repo/f", "count": 2}]}),
])
async def test_workspace_grep_uses_one_operation(monkeypatch, tmp_path, options, mode, payload):
    call = ToolCall("search", "grep", {"root": "computer", "pattern": "x", **options})
    context = _context(tmp_path, call)

    async def request(operation, arguments, result_type, **kwargs):
        assert operation == "filesystem.grep.extended"
        assert arguments["outputMode"] == mode
        assert arguments["context"] == options.get("context", 0)
        return result_type.model_validate({**payload, "truncated": False})

    context.execution_client = SimpleNamespace(agent_id=uuid4(), current_directory="/repo", request=request)
    monkeypatch.setattr(mock_tools_access, "allow", AsyncMock(return_value=True))
    result = await tool_registry.execute(call, context)
    assert payload.items() <= json.loads(result.content).items()


def test_shell_schema_requires_the_selected_computers_shell_syntax() -> None:
    from mato_loop_backend.tools.computer import SHELL_RUN

    description = SHELL_RUN.description
    assert "PowerShell-compatible syntax on Windows" in description
    assert "POSIX-compatible syntax on POSIX Agents" in description
    assert "do not submit bash commands to a Windows Agent" in description


@pytest.mark.parametrize("extra", [False, True])
async def test_files_search_result_limit_requires_an_extra_eligible_result(tmp_path, extra) -> None:
    context = _context(tmp_path, ToolCall("search", "glob", {"root": "files", "pattern": "*.txt"}))
    root = context.root_files._files_path()
    for index in range(MAX_SEARCH_RESULTS + int(extra)):
        (root / f"{index:03}.txt").write_text("match\n")
    (root / ".git").mkdir()
    (root / ".git" / "excluded.txt").write_text("match\n")
    search = RootFileSearch(context.root_files)

    glob = await search.glob(FileRoot.SESSION, ".", "*.txt")
    grep = await search.grep(FileRoot.SESSION, ".", "match", "*.txt")

    assert len(glob["paths"]) == MAX_SEARCH_RESULTS
    assert len(grep["matches"]) == MAX_SEARCH_RESULTS
    assert glob["truncated"] is extra
    assert grep["truncated"] is extra


@pytest.mark.parametrize("length", [MAX_MATCH_TEXT, MAX_MATCH_TEXT + 1])
async def test_files_search_clips_text_without_stopping(tmp_path, length) -> None:
    context = _context(tmp_path, ToolCall("search", "grep", {"root": "files", "pattern": "x+"}))
    root = context.root_files._files_path()
    (root / "long.txt").write_bytes(b"x" * length + b"\r\nx\n")

    result = await RootFileSearch(context.root_files).grep(FileRoot.SESSION, ".", "x+", None)

    assert result == {
        "matches": [
            {"path": "long.txt", "line": 1, "text": "x" * MAX_MATCH_TEXT},
            {"path": "long.txt", "line": 2, "text": "x"},
        ],
        "truncated": length > MAX_MATCH_TEXT,
    }


async def test_files_search_continues_after_an_oversized_record(tmp_path) -> None:
    context = _context(tmp_path, ToolCall("search", "grep", {"root": "files", "pattern": "needle"}))
    (context.root_files._files_path() / "long.txt").write_text(
        ("x" * (300 * 1024) + "needle.\n") * 2 + "ä" * 2100 + "NeEdLe.\nneedle.\n",
        encoding="utf-8",
    )
    result = await RootFileSearch(context.root_files).grep(
        FileRoot.SESSION, "long.txt", "needle.", None, literal=True, case_sensitive=False, limit=1
    )
    assert result == {
        "matches": [{"path": "long.txt", "line": 3, "text": "ä" * 493 + "NeEdLe."}],
        "truncated": True,
    }


async def test_files_search_preserves_hidden_ignored_binary_and_symlink_behavior(tmp_path) -> None:
    context = _context(tmp_path, ToolCall("search", "grep", {"root": "files", "pattern": "needle"}))
    root = context.root_files._files_path()
    (root / "visible.py").write_text("needle\n")
    (root / ".hidden.py").write_text("needle\n")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "nested.py").write_text("needle\n")
    (root / "ignored.py").write_text("needle\n")
    (root / ".gitignore").write_text("ignored.py\n")
    (root / ".git").mkdir()
    (root / ".git" / "secret.py").write_text("needle\n")
    (root / "binary.py").write_bytes(b"\0needle\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("needle\n")
    (root / "escape").symlink_to(outside, target_is_directory=True)
    (root / "link.py").symlink_to(outside / "secret.py")
    search = RootFileSearch(context.root_files)

    glob = await search.glob(FileRoot.SESSION, ".", "*.py")
    assert glob == {"paths": ["binary.py", "ignored.py", "visible.py"], "truncated": False}
    for include in (None, "*.py"):
        grep = await search.grep(FileRoot.SESSION, ".", "needle", include)
        expected = [".hidden.py", ".hidden/nested.py", "visible.py"]
        if include:
            expected.append("ignored.py")
        assert [match["path"] for match in grep["matches"]] == sorted(expected)
        assert grep["truncated"] is False


def test_tool_catalog_exposes_types_but_model_schemas_do_not() -> None:
    catalog = tool_registry.catalog(ToolSettings(), IntegrationSettings())
    working_directory = next(
        group for group in catalog if group["id"] == "working_directory"
    )
    tools = {
        tool["name"]: tool
        for group in catalog
        for tool in group["tools"]
    }

    assert tools["web_search"]["toolType"] == "backend"
    assert tools["get_system_info"]["toolType"] == "computer"
    assert tools["read"]["toolType"] == "shared"
    assert working_directory["tools"] == []
    assert working_directory["actions"] == [{
        "capability": "working_directory.external",
        "label": "Zugriff außerhalb des Arbeitsverzeichnisses",
        "policy": "auto",
        "configurable": True,
        "allowedPolicies": ["disabled", "ask", "auto"],
        "available": True,
    }]
    assert tools["change_directory"]["actions"] == []
    change_directory_schema = next(
        schema
        for schema in tool_registry.schemas(
            IntegrationSettings(), execution_operations={"filesystem.resolve"}
        )
        if schema["name"] == "change_directory"
    )
    assert "_reason" in change_directory_schema["parameters"]["properties"]
    assert "_reason" not in change_directory_schema["parameters"]["required"]
    assert {tool["toolType"] for tool in tools.values()} == {
        "backend",
        "computer",
        "shared",
    }
    assert all(
        "toolType" not in schema and "tool_type" not in schema
        for schema in tool_registry.schemas(IntegrationSettings())
    )


@pytest.mark.parametrize("trust", [TrustLevel.PRIVATE, TrustLevel.PUBLIC])
def test_build_work_policies_follow_presets_and_overrides(trust):
    settings = ToolSettings().select_trust(trust)
    settings._agent_profile = build_profile()
    capabilities = ("session.read", "session.search", "session.handoff", "project.create", "automation.read",
                    "automation.create", "automation.update", "automation.run")
    assert all(tool_execution_policy(settings, key) == "auto" for key in capabilities)
    assert all(tool_execution_policy(settings, key) == "ask" for key in ("session.handoff_release", "automation.delete"))
    setattr(settings, f"{trust.value}_permission_preset", "ask_all")
    assert all(tool_execution_policy(settings, key) == "ask" for key in capabilities)
    settings.permissions.policies.update(dict.fromkeys(capabilities, ToolExecutionPolicy.DISABLED))
    assert all(tool_execution_policy(settings, key) == "disabled" for key in capabilities)


def test_automation_tools_have_bounded_schemas_catalog_and_policy_defaults() -> None:
    definitions = {
        name: tool_registry._definitions[name]
        for name in {
            "list_automations",
            "get_automation",
            "create_automation",
            "edit_automation",
            "run_automation",
            "delete_automation",
        }
    }
    catalog = tool_registry.catalog(ToolSettings(), IntegrationSettings())
    group = next(item for item in catalog if item["id"] == "automations")
    catalog_tools = {item["name"]: item for item in group["tools"]}

    assert set(catalog_tools) == set(definitions)
    assert definitions["create_automation"].actions[0].mutates
    assert definitions["edit_automation"].actions[0].mutates
    assert definitions["run_automation"].actions[0].mutates
    assert definitions["delete_automation"].actions[0].mutates
    assert "Reuse an existing automation for the same task" in definitions["create_automation"].description
    assert "current session" in definitions[
        "create_automation"
    ].description
    assert "Calendar event reminders use the calendar event tools" in definitions[
        "create_automation"
    ].description
    assert "cron+timezone or offset run_at" in definitions["create_automation"].description
    assert "cron+timezone or offset run_at" in definitions["edit_automation"].description
    assert tool_execution_policy(
        ToolSettings().select_trust(TrustLevel.PRIVATE), "automation.read"
    ) == ToolExecutionPolicy.AUTO
    assert tool_execution_policy(
        ToolSettings().select_trust(TrustLevel.PUBLIC), "automation.read"
    ) == ToolExecutionPolicy.ASK
    assert tool_execution_policy(ToolSettings(), "session.read") == ToolExecutionPolicy.AUTO
    for capability in (
        "automation.create",
        "automation.update",
        "automation.run",
        "automation.delete",
    ):
        assert tool_execution_policy(
            ToolSettings().select_trust(TrustLevel.PRIVATE), capability
        ) == ToolExecutionPolicy.ASK
        assert tool_execution_policy(
            ToolSettings().select_trust(TrustLevel.PUBLIC), capability
        ) == ToolExecutionPolicy.ASK
    for tool in catalog_tools.values():
        assert tool["actions"][0]["allowedPolicies"] == ["disabled", "ask", "auto"]

    create = definitions["create_automation"].schema()["parameters"]
    assert "source_session_id" not in create["properties"]
    assert "output_session_id" not in create["properties"]
    assert "triggers" not in create["properties"]
    assert create["properties"]["notification_mode"]["enum"] == ["always", "agent", "errors_only"]
    schedule_schema = create["properties"]["schedules"]["items"]
    schedule_schema = create["$defs"][schedule_schema["$ref"].rsplit("/", 1)[-1]]
    assert "run_at" in schedule_schema["properties"]
    assert "not with run_at" in schedule_schema["properties"]["valid_until"]["description"]
    assert "skill_id" not in create["properties"]
    edit = definitions["edit_automation"].schema()["parameters"]
    assert "output_mode" not in edit["properties"]
    assert "expected_revision" in edit["required"]
    for name in ("create_automation", "edit_automation"):
        schema = definitions[name].schema()["parameters"]
        assert "schedules" in schema["required"]
        assert schema["properties"]["schedules"].get("minItems", 0) == 0
        assert schema["properties"]["schedules"]["maxItems"] == 50
        assert "Empty when no time-based starts" in schema["properties"]["schedules"]["description"]


@pytest.mark.parametrize("arguments", [CreateAutomationArguments, EditAutomationArguments])
def test_manual_automation_arguments_require_explicit_schedules_and_forbid_archiving(arguments):
    draft = {"name": "Manual", "task": "Do work"}
    if arguments is EditAutomationArguments:
        draft.update(automation_id=uuid4(), expected_revision=1)
    assert arguments(**draft, schedules=[]).schedules == []
    with pytest.raises(ValidationError):
        arguments(**draft)
    with pytest.raises(ValidationError):
        arguments(**draft, schedules=[], archive_after_success=True)
    with pytest.raises(ValidationError):
        arguments(**draft, schedules=[{"cron": "0 8 * * *", "timezone": "UTC"}] * 51)


async def test_automation_argument_validation_rejects_invalid_schedule_and_output_mode(
    tmp_path,
) -> None:
    invalid_schedule = ToolCall(
        "create-invalid",
        "create_automation",
        {
            "name": "Test",
            "task": "Do work",
            "schedules": [
                {"cron": "0 0 0 * * *", "timezone": "UTC", "enabled": True}
            ],
        },
    )
    invalid_output = ToolCall(
        "edit-invalid",
        "edit_automation",
        {
            "automation_id": str(uuid4()),
            "expected_revision": 1,
            "name": "Test",
            "task": "Do work",
            "schedules": [{"cron": "0 0 * * *", "timezone": "UTC"}],
            "output_mode": "none",
            "output_session_required": True,
        },
    )

    first = await tool_registry.execute(
        invalid_schedule, _context(tmp_path, invalid_schedule)
    )
    second = await tool_registry.execute(invalid_output, _context(tmp_path, invalid_output))

    assert first.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}
    assert second.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}


def test_automation_schedule_arguments_accept_one_time_schedule() -> None:
    schedule = AutomationScheduleArguments.model_validate(
        {
            "cron": None,
            "timezone": "Europe/Berlin",
            "run_at": "2026-08-21T10:30:00+02:00",
        }
    )

    assert schedule.run_at == datetime(2026, 8, 21, 8, 30, tzinfo=UTC)
    assert schedule.timezone is None
    with pytest.raises(ValueError):
        AutomationScheduleArguments.model_validate(
            {
                "cron": "0 8 * * *",
                "run_at": "2026-08-21T10:30:00+02:00",
            }
        )

    with pytest.raises(ValueError):
        CreateAutomationArguments.model_validate(
            {
                "name": "Bericht",
                "task": "Erstellen",
                "skill_id": "none",
                "schedules": [{"run_at": "2026-08-21T10:30:00+02:00"}],
            }
        )
    with pytest.raises(ValueError):
        CreateAutomationArguments.model_validate(
            {
                "name": "Bericht",
                "task": "Erstellen",
                "archive_after_success": True,
                "schedules": [{"cron": "0 8 * * *", "timezone": "UTC"}],
            }
        )

    recurring = AutomationScheduleArguments.model_validate(
        {
            "cron": "0 8 * * *",
            "timezone": "Europe/Berlin",
            "valid_until": "2026-08-28T08:00:00+02:00",
        }
    )
    assert recurring.valid_until == datetime(2026, 8, 28, 6, tzinfo=UTC)
    with pytest.raises(ValueError):
        AutomationScheduleArguments.model_validate(
            {
                "run_at": "2026-08-21T10:30:00+02:00",
                "valid_until": "2026-08-28T10:30:00+02:00",
            }
        )


@pytest.mark.parametrize("sensitive, recheck", [("deny", "allow"), ("allow", "deny"), ("allow", "allow")])
async def test_public_get_automation_requires_both_permissions(tmp_path, monkeypatch, sensitive, recheck):
    call = ToolCall("get", "get_automation", {"automation_id": str(uuid4())})
    context = _context(tmp_path, call)
    context.model_trust_level = TrustLevel.PUBLIC
    target = ChatSession(id=uuid4(), user_id=context.session.user_id, trust_level="private")
    automation = Automation(id=UUID(call.arguments["automation_id"]), execution_session_id=target.id,
                            name="Report", revision=1, task="Private job", schedules=[])
    monkeypatch.setattr(mock_tools_automations.AutomationService, "owned", AsyncMock(return_value=automation))
    context.db.scalar.return_value = target

    async def authorize(request, *, check_only=False):
        if request.capability == "session.read_sensitive":
            assert request.resource_scope == str(target.id)
            return PermissionDecision(sensitive)
        assert request.capability == "automation.read"
        return PermissionDecision(recheck) if check_only else PermissionDecision.ALLOW

    context.ask_handler = authorize
    result = await tool_registry.execute(call, context)
    if sensitive == recheck == "allow":
        assert result.trust_level == TrustLevel.PRIVATE and json.loads(result.content)["task"] == "Private job"
    else:
        assert result.metadata.get("errorCode") == "permission.denied" and "Private job" not in result.content


@pytest.mark.parametrize("manual", [False, True])
async def test_create_automation_approval_uses_current_session_boundaries(
    tmp_path, monkeypatch, manual
) -> None:
    model_id = uuid4() if manual else None
    call = ToolCall(
        "create",
        "create_automation",
        {
            "name": "Bericht",
            "task": "Erstelle den Bericht",
            "model_id": str(model_id) if model_id else None,
            "enabled": True,
            **({} if manual else {"run_action": "notify", "overlap": "merge"}),
            "schedules": [] if manual else [
                {
                    "cron": "0 8 * * *",
                    "timezone": "Europe/Berlin",
                    "valid_until": "2026-08-28T08:00:00+02:00",
                }
            ],
        },
    )
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.db.get.return_value = AgentRun(id=context.run_id, session_id=context.session.id)
    created = Automation(
        id=uuid4(),
        user_id=context.session.user_id,
        execution_session_id=uuid4(),
        name="Bericht",
        task="Erstelle den Bericht",
        revision=1,
        enabled=True,
    )
    create = AsyncMock(return_value=created)
    monkeypatch.setattr(mock_tools_automations.AutomationService, "create", create)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    permission = context.ask_handler.await_args.args[0]
    assert permission.capability == "automation.create"
    assert _run_action_scope(permission, call) != _run_action_scope(permission, ToolCall("again", call.name, call.arguments))
    assert permission.approval_details["destinationApproval"] == manual
    assert permission.title == "Automation erstellen?"
    assert next(item.value for item in permission.display_items if item.label == "Status") == "Wird aktiviert."
    assert next(item.format for item in permission.display_items if item.label == "Aufgabe") == "text"
    assert permission.approval_details["automationPreview"]["sessionId"] == str(context.session.id)
    if manual:
        assert permission.approval_details["automationPreview"]["schedules"] == []
        assert next(item for item in permission.display_items if item.label == "Zeitpläne").value == ("Keine Zeitpläne",)
        assert create.await_args.kwargs["schedules"] == []
    else:
        assert permission.approval_details["automationPreview"]["schedules"][0][
            "valid_until"
        ] == "2026-08-28T08:00:00+02:00"
        assert create.await_args.kwargs["schedules"][0]["valid_until"] == datetime(
            2026, 8, 28, 6, tzinfo=UTC
        )
    assert create.await_args.kwargs["session_id"] == context.session.id
    preview = permission.approval_details["automationPreview"]
    assert preview["action"] == create.await_args.kwargs["action"] == ("agent" if manual else "notify")
    assert preview["overlap"] == create.await_args.kwargs["overlap"] == ("skip" if manual else "merge")
    assert create.await_args.kwargs["notification_mode"] == "agent"
    assert create.await_args.kwargs["model_id"] == model_id


async def test_edit_automation_approval_labels_removing_schedules_as_manual(tmp_path, monkeypatch):
    automation_id = uuid4()
    call = ToolCall("edit", "edit_automation", {
        "automation_id": str(automation_id), "expected_revision": 1,
        "name": "Manual", "task": "Do work", "schedules": [],
    })
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.db.get.return_value = AgentRun(id=context.run_id, session_id=context.session.id)
    automation = Automation(
        id=automation_id, user_id=context.session.user_id, revision=1, name="Manual", execution_session_id=context.session.id,
        task="Do work", enabled=True, notification_mode="errors_only", action="notify", overlap="queue",
        model_id=uuid4(),
        schedules=[AutomationSchedule(
            cron_expression="0 8 * * *", timezone="UTC", enabled=True,
        )],
    )
    monkeypatch.setattr(mock_tools_automations.AutomationService, "owned", AsyncMock(return_value=automation))
    replace = AsyncMock(return_value=automation)
    monkeypatch.setattr(mock_tools_automations.AutomationService, "replace", replace)
    result = await tool_registry.execute(call, context)
    assert not result.is_error
    permission = context.ask_handler.await_args.args[0]
    assert permission.capability == "automation.update"
    changes = permission.approval_details["automationChange"]["changes"]
    assert any(change.endswith(" -> Keine Zeitpläne") for change in changes)
    assert any(change.endswith(" -> Aktuelles Sessionmodell") for change in changes)
    assert replace.await_args.kwargs["schedules"] == []
    assert (replace.await_args.kwargs["action"], replace.await_args.kwargs["overlap"]) == ("notify", "queue")
    assert replace.await_args.kwargs["notification_mode"] == "errors_only"
    assert replace.await_args.kwargs["expected_revision"] == 1
    assert replace.await_args.kwargs["model_id"] is None


@pytest.mark.parametrize("action", ["agent", "notify"])
async def test_run_automation_rechecks_revision_after_approval_and_reports_queue_status(
    tmp_path, monkeypatch, action
) -> None:
    automation_id = uuid4()
    call = ToolCall(
        "run",
        "run_automation",
        {"automation_id": str(automation_id), "expected_revision": 3},
    )
    context = _context(tmp_path, call)
    context.session.session_type = "chat"
    context.db.get.return_value = AgentRun(id=context.run_id, session_id=context.session.id)
    automation = Automation(
        id=automation_id,
        user_id=context.session.user_id,
        execution_session_id=uuid4(),
        name="Bericht",
        action=action,
        task="x" * 4001,
        revision=3,
    )
    run = AutomationRun(
        id=uuid4(),
        automation_id=automation.id,
        automation_revision=3,
        trigger="manual",
        status="queued" if action == "agent" else "completed",
        definition_snapshot={},
    )
    monkeypatch.setattr(
        mock_tools_automations.AutomationService, "owned", AsyncMock(return_value=automation)
    )
    enqueue = AsyncMock(return_value=run)
    monkeypatch.setattr(mock_tools_automations.AutomationService, "enqueue_manual", enqueue)

    result = await tool_registry.execute(call, context)
    await asyncio.sleep(0)

    assert not result.is_error
    permission = context.ask_handler.await_args.args[0]
    assert permission.resource_type == "automation"
    assert permission.approval_details["destinationApproval"]
    assert json.loads(result.content)["queued"] == (action == "agent")
    if action == "notify":
        assert next(item.value for item in permission.display_items if item.label == "Text") == "x" * 4000
    assert enqueue.await_args.kwargs["expected_revision"] == 3

    context.db.get.return_value.automation_origin = True
    assert (await tool_registry.execute(call, context)).is_error
    context.model_trust_level = TrustLevel.PUBLIC
    automation.revision += 1
    stale = await tool_registry.execute(call, context)
    assert stale.metadata.get("errorCode") == "automation.changed" and "currentRevision" not in stale.content
    enqueue.assert_awaited_once()


async def test_delete_automation_approval_calls_central_revision_checked_service(
    tmp_path, monkeypatch
) -> None:
    automation_id = uuid4()
    call = ToolCall(
        "delete",
        "delete_automation",
        {"automation_id": str(automation_id), "expected_revision": 7},
    )
    context = _context(tmp_path, call)
    automation = Automation(
        id=automation_id,
        user_id=context.session.user_id,
        execution_session_id=uuid4(),
        name="Alt",
        task="Alt",
        revision=7,
    )
    monkeypatch.setattr(
        mock_tools_automations.AutomationService, "owned", AsyncMock(return_value=automation)
    )
    delete = AsyncMock()
    monkeypatch.setattr(mock_tools_automations.AutomationService, "delete", delete)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    permission = context.ask_handler.await_args.args[0]
    assert permission.capability == "automation.delete"
    assert permission.risk_level == "high"
    delete.assert_awaited_once_with(
        context.db,
        automation.id,
        context.session.user_id,
        expected_revision=7,
    )

def test_inactive_capability_catalog_includes_installed_tools_without_schemas() -> None:
    integrations = IntegrationSettings(
        adapter_availability={"caldav": "disabled"}
    )
    settings = ToolSettings()
    capabilities = mock_tools_catalog.effective_tool_capabilities(settings)
    effective = tool_registry.effective(
        integrations,
        tool_capabilities=capabilities,
        tool_settings=settings,
    )

    groups = tool_registry.inactive_capability_groups(
        integrations,
        frozenset(effective.tools),
        webfetch_enabled=False,
        web_search_enabled=True,
        memory_enabled=False,
        memory_write_enabled=False,
        tool_capabilities=capabilities,
        tool_settings=settings,
    )
    catalog = "\n".join(groups)

    assert "write_file" in effective.tools
    assert "write_file" not in catalog
    assert "generate_image" not in catalog
    assert "Memory: enable it for the session and its model." in catalog
    assert 'Web: enable access in the session or under "Einstellungen > Tools".' in catalog
    assert "memory_browse" not in catalog
    assert "webfetch" not in catalog
    assert "calendar_create_event" not in catalog
    assert 'Integrations: check the connection under "Integrationen" and access in the agent profile.' in catalog
    assert "question" not in catalog
    assert "parameters" not in catalog


@pytest.mark.parametrize(
    ("session_type", "has_parent", "expects_hint"),
    [("chat", False, True), ("chat", True, False), ("automation", False, False)],
)
def test_turn_tool_offer_by_session_type(session_type, has_parent, expects_hint) -> None:
    session = _session()
    session.session_type = session_type
    session.parent_session_id = uuid4() if has_parent else None
    skill = SkillDefinition(name="Review", description="Review the text.", instructions="Review.")
    tools = select_turn_tools(
        AgentRun(execution_agent_id=uuid4(), execution_operations=["integration.browser.execute"]),
        session,
        model=ModelConfig(provider_id=uuid4(), model_id="test", supports_tools=True),
        ai_settings=AiSettings(),
        tool_settings=ToolSettings(),
        integration_settings=IntegrationSettings(),
        project=None,
        skill_state=RunSkillState(catalog={skill.id: skill}),
        active_profile=None,
        ceiling=None,
        delegated=False,
        memory_read_enabled=False,
        memory_write_enabled=False,
        web_fetch_enabled=False,
        memory_write_pending=False,
        source_review_pending=None,
        render_pending=False,
        tool_budget_exhausted=False,
    )

    assert any(hint.startswith("Browser:") for hint in tools.inactive_groups) == expects_hint
    if session_type == "chat" and not has_parent:
        assert tools.offered_names <= {schema["name"] for schema in tools.schemas}


def test_policy_disabled_integration_tool_points_to_integration_settings(monkeypatch) -> None:
    _shared_adapter(monkeypatch, AsyncMock())
    integrations = IntegrationSettings(instances=[_shared_integration("Tasks")])
    settings = _tool_settings(
        {"policies": {"tasks.read": "disabled"}}
    )
    effective = tool_registry.effective(
        integrations,
        tool_settings=settings,
    )

    groups = tool_registry.inactive_capability_groups(
        integrations,
        frozenset(effective.tools),
        webfetch_enabled=False,
        web_search_enabled=True,
        memory_enabled=False,
        memory_write_enabled=False,
        tool_capabilities=frozenset(),
        tool_settings=settings,
    )
    assert 'Integrations: check the connection under "Integrationen" and access in the agent profile.' in groups
    assert all("tasks_read" not in group for group in groups)


@pytest.mark.parametrize("trust", list(TrustLevel))
@pytest.mark.parametrize("preset", ["balanced", "ask_changes", "ask_delete"])
async def test_session_file_operations_follow_delete_confirmation_preset(tmp_path, trust, preset) -> None:
    context = _context(tmp_path, ToolCall("setup", "write_file", {}))
    context.tool_settings = ToolSettings(
        private_permission_preset=preset,
        public_permission_preset=preset,
        private_permissions={"policies": {"filesystem.delete": "auto"}},
        public_permissions={"policies": {"filesystem.delete": "auto"}},
    ).select_trust(trust)
    context.model_trust_level = trust
    context.db.scalar.return_value = None
    context.db.scalars.return_value = Mock(all=Mock(return_value=[]))
    decisions = []

    async def authorize(request):
        policy = _tool_policy(context.tool_settings, context.integration_settings, request)
        decision = await PermissionPolicy.evaluate(
            context.db, context.session, request, context.root_files, policy,
            trust_level=trust,
        )
        decisions.append(decision)
        return decision

    context.ask_handler = authorize
    effective = tool_registry.effective(
        context.integration_settings, tool_settings=context.tool_settings
    )
    operations = [
        ("write_file", {"root": "files", "path": "note.txt", "content": "before"}),
        ("read", {"root": "files", "path": "note.txt"}),
        ("glob", {"root": "files", "pattern": "*.txt"}),
        ("grep", {"root": "files", "pattern": "before"}),
        ("provide_file", {"root": "files", "path": "note.txt"}),
        ("edit_file", {
            "root": "files", "path": "note.txt", "oldString": "before", "newString": "after",
        }),
        ("create_directory", {"root": "files", "path": "output"}),
        ("copy_path", {
            "source_root": "files", "source_path": "note.txt",
            "destination_root": "files", "destination_path": "output/copy.txt",
        }),
        ("move_path", {
            "source_root": "files", "source_path": "output/copy.txt",
            "destination_root": "files", "destination_path": "output/moved.txt",
        }),
        ("delete_path", {"root": "files", "path": "output/moved.txt"}),
    ]
    for name, arguments in operations:
        context.tool_call = ToolCall(name, name, arguments)
        decisions.clear()
        result = await effective.execute(context.tool_call, context)
        deleting = name == "delete_path"
        assert result.is_error is deleting, (name, result.content)
        assert decisions == [
            PermissionDecision.ASK if deleting else PermissionDecision.ALLOW
        ] * (2 if name in {"copy_path", "move_path"} else 1)

    assert context.root_files.read_file("session", "output/moved.txt").content == "1: after"


async def test_disabling_tool_during_approval_prevents_file_write(tmp_path, monkeypatch):
    from mato_loop_backend.agent.runtime import AgentRuntime

    call = ToolCall("write", "write_file", {"root": "files", "path": "blocked.txt", "content": "blocked"})
    context = _context(tmp_path, call)
    context.db.scalar.return_value = None
    context.db.scalars.return_value = Mock(all=Mock(return_value=[]))
    current = ToolSettings()
    current.private_permissions.policies["session.files.write"] = ToolExecutionPolicy.ASK
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_agent_profile_tools", AsyncMock(return_value=(current, None)))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_effective_integrations", AsyncMock(return_value=context.integration_settings))

    async def approve(*_args, **_kwargs):
        current.tool_availability["write_file"] = False
        return "allow_once"

    approval = AsyncMock(side_effect=approve)
    monkeypatch.setattr(AgentRuntime, "_request_approval", approval)
    run = AgentRun(id=context.run_id, session_id=context.session.id, trust_level="private")
    context.ask_handler = lambda request: AgentRuntime._authorize(context.db, run, context.session, call, request, context.root_files)
    result = await tool_registry.effective(context.integration_settings, tool_settings=context.tool_settings).execute(call, context)
    assert (approval.await_count, result.metadata.get("errorCode"), (context.root_files.resolve("session", ".") / "blocked.txt").exists()) == (1, "permission.denied", False)


@pytest.mark.parametrize("name", ["copy_path", "move_path"])
@pytest.mark.parametrize("trust", list(TrustLevel))
async def test_transfer_source_denial_skips_destination_approval(tmp_path, monkeypatch, name, trust):
    call = ToolCall(name, name, {
        "source_root": "files", "source_path": "source.txt",
        "destination_root": "files", "destination_path": "destination.txt",
    })
    context = _context(tmp_path, call)
    context.tool_settings = ToolSettings().select_trust(trust)
    context.ask_handler = AsyncMock(return_value=PermissionDecision.DENY)
    context.root_files.write_file("session", "source.txt", "unchanged")
    dispatch = Mock(side_effect=AssertionError("Denied source must not be changed"))
    monkeypatch.setattr(context.root_files, name, dispatch)
    result = await tool_registry.effective(
        context.integration_settings, tool_settings=context.tool_settings
    ).execute(call, context)
    assert result.is_error
    assert json.loads(result.content)["error"]["code"] == "permission.denied"
    context.ask_handler.assert_awaited_once()
    dispatch.assert_not_called()
    assert context.root_files.read_file("session", "source.txt").content == "1: unchanged"


def test_global_policy_removes_tools_requiring_a_disabled_action() -> None:
    settings = _tool_settings(
        {"policies": {"filesystem.delete": "disabled", "session.files.delete": "disabled"}}
    )

    offered = {
        item["name"]
        for item in tool_registry.effective(
            IntegrationSettings(),
            tool_settings=settings,
        ).schemas()
    }

    assert "delete_path" not in offered
    assert "move_path" in offered
    assert "write_file" in offered


async def test_web_search_does_not_replace_a_removed_provider(
    tmp_path, monkeypatch
) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    settings = IntegrationSettings()
    current_tools = ToolSettings.model_validate(
        {"webSearch": {"primaryProvider": f"searxng:{integration.id}"}}
    )
    effective = tool_registry.effective(
        settings, tool_settings=current_tools
    )
    call = ToolCall(
        id="stale-search",
        name="web_search",
        arguments={"query": "OpenWrt TL-MR6400 support status 2024 2025"},
    )
    context = _context(tmp_path, call)
    context.integration_settings = settings
    async def load_settings(_db, settings_type, **_kwargs):
        if settings_type is IntegrationSettings:
            return IntegrationSettings()
        return current_tools

    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(side_effect=load_settings)
    )
    search = AsyncMock()
    monkeypatch.setattr(mock_tools_web, 'search_web', search)

    result = await effective.execute(call, context)

    assert result.metadata["errorCode"] == "tool.unavailable"
    search.assert_not_awaited()


async def test_web_search_rejects_changed_bound_provider_configuration(
    tmp_path, monkeypatch
) -> None:
    integration = IntegrationInstance(
        name="Intern",
        integration_type="search",
        adapter_type="searxng",
        config={"base_url": "https://search.example.com"},
    )
    integrations = IntegrationSettings(instances=[integration])
    tool_settings = _tool_settings(
        {"webSearch": {"primaryProvider": f"searxng:{integration.id}"}}
    )
    effective = tool_registry.effective(
        integrations, tool_settings=tool_settings
    )
    changed = integration.model_copy(deep=True)
    changed.config = {"base_url": "https://other.example.com"}

    async def load_settings(_db, settings_type, **_kwargs):
        return (
            IntegrationSettings(instances=[changed])
            if settings_type is IntegrationSettings
            else tool_settings
        )

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    search = AsyncMock(side_effect=AssertionError("Changed provider must not be used"))
    monkeypatch.setattr(mock_tools_web, 'search_web', search)
    call = ToolCall(
        id="search", name="web_search", arguments={"query": "MatoLoop"}
    )

    result = await effective.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.unavailable"}
    search.assert_not_awaited()


async def test_web_search_rejects_an_invalid_provider_result(tmp_path, monkeypatch) -> None:
    call = ToolCall(
        id="invalid-search",
        name="web_search",
        arguments={"query": "MatoLoop"},
    )
    context = _context(tmp_path, call)

    async def load_settings(_db, settings_type, **_kwargs):
        return (
            IntegrationSettings()
            if settings_type is IntegrationSettings
            else ToolSettings()
        )

    monkeypatch.setattr(SettingsStore, "load", load_settings)
    monkeypatch.setattr(mock_tools_web, 'search_web', AsyncMock(return_value="not-json"))

    result = await tool_registry.execute(call, context)

    assert result.is_error is True
    assert result.metadata == {"errorCode": "integration.invalidResponse"}


async def test_missing_workspace_returns_structured_error_without_approval(tmp_path) -> None:
    call = ToolCall(
        id="read",
        name="read",
        arguments={"root": "computer", "path": "notes.txt"},
    )
    context = _context(tmp_path, call)

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "file.workspaceNotSelected"}
    context.ask_handler.assert_not_awaited()


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize(("changes", "is_default"), [
    ({"instructions": "Antworte direkt."}, False),
    ({"instructions": "Antworte direkt."}, True),
    ({"set_as_default": True}, False),
    ({"set_as_default": False}, True),
])
async def test_update_agent_identity_uses_ask_policy(monkeypatch, tmp_path, changes, is_default) -> None:
    tool_settings = _tool_settings({"policies": {
        "settings.personal.read": "disabled", "settings.personal.update": "disabled",
        "settings.agent_identity.update": "ask", "settings.user_profile.update": "disabled",
    }})
    persona = PersonaProfile(name="Direkt", instructions="Alt")
    identity = UserAgentIdentitySettings(personas=[persona], default_persona_id=persona.id if is_default else None,
                                         profile_personas={} if is_default else {GENERAL_PROFILE_ID: persona.id})

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            ToolSettings: tool_settings,
            AiProviderSettings: AiSettings(),
            UserAgentIdentitySettings: identity,
        }.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="identity",
        name="customize_matoloop",
        arguments={
            "action": "update", "area": "agent_identity",
            "changes": {"display_name": "Ada", **changes},
        },
    )
    context = _context(tmp_path, call)
    _mock_value = AsyncMock(return_value=SimpleNamespace(id=GENERAL_PROFILE_ID))
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    _mock_value = AsyncMock(
            return_value=EffectiveAgentIdentity(
                display_name="MatoLoop",
                persona=persona,
                persona_editable=True,
            )
        )
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_effective_agent_identity', _mock_value)

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content) == {
        "displayName": "Ada",
        "personaName": "Direkt",
        "instructionsUpdated": "instructions" in changes,
        "instructionsScope": "all_agents_using_persona" if "instructions" in changes else None,
        "personalDefaultPersonaId": str(persona.id) if changes.get("set_as_default", is_default) else None,
        "effectiveFrom": "next_run",
    }
    assert result.metadata["agentIdentity"]["displayName"] == "Ada"
    context.ask_handler.assert_awaited_once()
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "settings.agent_identity.update"
    assert request.resource_type == "agent_identity"
    assert request.resource_scope == str(context.session.user_id)
    assert {item.label: item.value for item in request.display_items} == {
        "Agent-Name": "Ada",
        **({"Persona-Anweisungen": changes["instructions"]} if "instructions" in changes else {}),
        **({"Persönlicher Standard": "ja" if changes["set_as_default"] else "aufheben"} if "set_as_default" in changes else {}),
    }
    save.assert_awaited_once()
    assert identity.display_name == "Ada"
    assert (identity.profile_personas, identity.personas[0].instructions) == (
        {} if is_default else {GENERAL_PROFILE_ID: persona.id}, changes.get("instructions", "Alt"),
    )


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize("changes", [{"instructions": "Sei freundlich."}, {"instructions": "Sei freundlich.", "set_as_default": True}, {"set_as_default": True}])
async def test_update_agent_identity_auto_skips_approval(monkeypatch, tmp_path, changes) -> None:
    tool_settings = _tool_settings(
        {"policies": {"settings.agent_identity.update": "auto"}}
    )
    persona = PersonaProfile(name="Freundlich", instructions="Alt")
    identity = UserAgentIdentitySettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            ToolSettings: tool_settings,
            AiProviderSettings: AiSettings(),
            UserAgentIdentitySettings: identity,
        }.get(settings_type, settings_type())

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    call = ToolCall(
        id="identity-auto",
        name="customize_matoloop",
        arguments={"action": "update", "area": "agent_identity", "changes": changes},
    )
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    _set_profile_settings(context, tool_settings)
    _mock_value = AsyncMock(return_value=SimpleNamespace(id=GENERAL_PROFILE_ID, name="Agent"))
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    _mock_value = AsyncMock(
            return_value=EffectiveAgentIdentity(
                display_name="MatoLoop",
                persona=persona,
                persona_editable=True,
            )
        )
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_effective_agent_identity', _mock_value)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    context.ask_handler.assert_not_awaited()
    created = identity.personas[0]
    assert (created.instructions, identity.default_persona_id, identity.profile_personas) == (
        changes.get("instructions", "Alt"), created.id if changes.get("set_as_default") else None,
        {} if changes.get("set_as_default") else {GENERAL_PROFILE_ID: created.id},
    )


@pytest.mark.usefixtures("mock_db_settings")
@pytest.mark.parametrize(("changes", "revoked"), [
    ({"instructions": "Neu"}, False), ({"set_as_default": True}, False),
    ({"set_as_default": True}, True), ({"set_as_default": False}, True),
])
async def test_update_agent_identity_rejects_changed_approved_persona(
    monkeypatch, tmp_path, changes, revoked
) -> None:
    tool_settings = _tool_settings({})
    first = PersonaProfile(name="Erste", instructions="Alt")
    second = PersonaProfile(name="Zweite", instructions="Alt")
    identity = UserAgentIdentitySettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            ToolSettings: tool_settings,
            AiProviderSettings: AiSettings(),
            UserAgentIdentitySettings: identity,
        }.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    context = _context(
        tmp_path,
        ToolCall(
            id="identity-race",
            name="customize_matoloop",
            arguments={"action": "update", "area": "agent_identity", "changes": changes},
        ),
    )
    _mock_value = AsyncMock(return_value=object())
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    _mock_value = AsyncMock(
            side_effect=[
                EffectiveAgentIdentity(
                    display_name="MatoLoop", persona=first, persona_editable=True
                ),
                EffectiveAgentIdentity(
                    display_name="MatoLoop", persona=first if revoked else second, persona_editable=not revoked
                ),
            ]
        )
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_effective_agent_identity', _mock_value)

    result = await tool_registry.execute(context.tool_call, context)

    assert result.metadata == {"errorCode": "tool.unavailable"}
    save.assert_not_awaited()


@pytest.mark.usefixtures("mock_db_settings")
async def test_update_agent_identity_rejects_persona_changed_since_run_start(
    monkeypatch, tmp_path
) -> None:
    tool_settings = _tool_settings({})
    prompted = PersonaProfile(name="Prompt", instructions="Alt")
    current = PersonaProfile(name="Aktuell", instructions="Alt")
    context = _context(
        tmp_path,
        ToolCall(
            id="identity-frozen",
            name="customize_matoloop",
            arguments={"action": "update", "area": "agent_identity", "changes": {"instructions": "Neu"}},
        ),
    )
    context.agent_persona_id = prompted.id
    _mock_value = AsyncMock(return_value=object())
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_agent_profile', _mock_value)
    _mock_value = AsyncMock(
            return_value=EffectiveAgentIdentity(
                display_name="MatoLoop", persona=current, persona_editable=True
            )
        )
    for _mock_target in (mock_tools_identity, mock_tools_coding,):
        monkeypatch.setattr(_mock_target, 'load_effective_agent_identity', _mock_value)
    monkeypatch.setattr(
        SettingsStore,
        "load",
        AsyncMock(
            side_effect=lambda _db, settings_type, **_kwargs: {
                ToolSettings: tool_settings,
                AiProviderSettings: AiSettings(),
            }.get(settings_type, settings_type())
        ),
    )
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)

    result = await tool_registry.execute(context.tool_call, context)

    assert result.metadata == {"errorCode": "tool.unavailable"}
    context.ask_handler.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.parametrize("personal_update", ["ask", "disabled"])
async def test_update_user_profile_uses_ask_policy_and_preserves_other_scope(
    monkeypatch, tmp_path, personal_update,
) -> None:
    tool_settings = _tool_settings(
        {"policies": {"settings.personal.update": personal_update, "settings.user_profile.update": "ask"}}
    )
    profile = UserProfileSettings(
        full_name={"both": "Ada Lovelace"},
        preferred_name={"both": "Ada"},
        primary_residence={"both": "Wien"},
    )

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            ToolSettings: tool_settings,
            UserProfileSettings: profile,
        }.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="profile",
        name="customize_matoloop",
        arguments={
            "action": "update", "area": "user_profile",
            "changes": {"full_name": "Grace Hopper", "preferred_name": "Grace", "primary_residence": None},
        },
    )
    context = _context(tmp_path, call)
    context.model_trust_level = TrustLevel.PRIVATE

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content) == {
        "updatedFields": ["full_name", "preferred_name", "primary_residence"],
        "modelScope": "private_models",
        "effectiveFrom": "next_run",
    }
    context.ask_handler.assert_awaited_once()
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "settings.user_profile.update"
    assert request.resource_type == "user_profile"
    assert "private Modelle" in request.summary
    assert "vollständigen Namen" in request.summary
    saved = save.await_args.args[1]
    assert saved.full_name.private_only == "Grace Hopper"
    assert saved.full_name.public_only == "Ada Lovelace"
    assert saved.preferred_name.both is None
    assert saved.preferred_name.private_only == "Grace"
    assert saved.preferred_name.public_only == "Ada"
    assert saved.primary_residence.private_only is None
    assert saved.primary_residence.public_only == "Wien"


async def test_update_user_profile_both_models_auto_skips_approval(
    monkeypatch, tmp_path
) -> None:
    tool_settings = _tool_settings(
        {"policies": {"settings.user_profile.update": "auto"}}
    )

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            ToolSettings: tool_settings,
            UserProfileSettings: UserProfileSettings(
                preferred_name={"privateOnly": "Ada", "publicOnly": "A."}
            ),
        }.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="profile-auto",
        name="customize_matoloop",
        arguments={"action": "update", "area": "user_profile", "model_scope": "both_models",
                   "changes": {"preferred_name": "Grace"}},
    )
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    _set_profile_settings(context, tool_settings)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    context.ask_handler.assert_not_awaited()
    saved = save.await_args.args[1]
    assert saved.preferred_name.both == "Grace"
    assert saved.preferred_name.private_only is None
    assert saved.preferred_name.public_only is None


@pytest.mark.parametrize("area,capability,changes", [
    ("agent_identity", "settings.agent_identity.update", {"display_name": "Ada"}),
    ("user_profile", "settings.user_profile.update", {"preferred_name": "Ada"}),
])
async def test_personal_settings_offer_and_list_follow_single_update_policy(
    monkeypatch, tmp_path, area, capability, changes,
) -> None:
    settings = _tool_settings({"policies": {
        "settings.personal.read": "disabled", "settings.personal.update": "disabled",
        "settings.agent_identity.update": "disabled", "settings.user_profile.update": "disabled",
        capability: "ask",
    }})
    effective = tool_registry.effective(IntegrationSettings(), tool_settings=settings)
    assert "customize_matoloop" in effective.tools
    assert not {"update_agent_identity", "update_user_profile"} & effective.tools.keys()

    call = ToolCall("list", "customize_matoloop", {"action": "list"})
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=settings))
    result = await effective.execute(call, context)
    assert set(json.loads(result.content)["areas"]) == {area}

    settings.permissions.policies[capability] = ToolExecutionPolicy.DISABLED
    stale_call = ToolCall("update", "customize_matoloop", {
        "action": "update", "area": area, "changes": changes,
    })
    context.tool_call = stale_call
    result = await effective.execute(stale_call, context)
    assert result.metadata == {"errorCode": "tool.unavailable"}
    context.ask_handler.assert_not_awaited()
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize("area", [None, "integrations"])
async def test_personal_settings_advertises_mcp_oauth_ui_setup(monkeypatch, tmp_path, area):
    call = ToolCall("mcp-list", "customize_matoloop", {"action": "list", "area": area})
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=IntegrationSettings(adapter_availability={"mcp_streamable_http": "full"})))
    result = await tool_registry.execute(call, context)
    info = json.loads(result.content)["areas"]["integrations"]["mcp_streamable_http"]
    assert "oauth" in info["authenticationModes"] and info["oauthSetup"]["settingsPath"] == "/settings/mcp"


async def test_personal_settings_invalid_list_reports_changes_field(tmp_path):
    call = ToolCall("invalid-list", "customize_matoloop", {"action": "list", "changes": {"enabled": True}})
    result = await tool_registry.execute(call, _context(tmp_path, call))
    assert json.loads(result.content)["error"]["field"] == "changes"


def test_secret_input_available_without_shell_and_with_shell() -> None:
    for execution_operations in (frozenset(), frozenset({"shell.run"})):
        tools = tool_registry.effective(
            IntegrationSettings(), tool_settings=ToolSettings(),
            execution_operations=execution_operations,
        ).tools
        assert "secret_input" in tools
        assert "customize_matoloop" in tools
        assert ("shell_run" in tools) == bool(execution_operations)


def test_personal_settings_rejects_ui_preferences_and_raw_credentials() -> None:
    from mato_loop_backend.tools.personal_integrations import IntegrationChanges

    with pytest.raises(ValidationError):
        tool_registry._definitions["customize_matoloop"].arguments_model.model_validate({
            "action": "update", "area": "preferences", "changes": {"dark_mode": True},
        })
    with pytest.raises(ValidationError):
        IntegrationChanges.model_validate({"secret_refs": {"password": "plaintext"}})


async def test_personal_variable_is_saved_from_protected_reference(monkeypatch, tmp_path) -> None:
    secret_id = uuid4()
    call = ToolCall("variable", "customize_matoloop", {
        "action": "create", "area": "variables",
        "changes": {"name": "MEALIE_TOKEN", "value_ref": f"run-secret:{secret_id}"},
    })
    context = _context(tmp_path, call)
    context.one_time_secrets[secret_id] = "private-token"
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    create = AsyncMock(return_value=SimpleNamespace(id=uuid4(), label="MEALIE_TOKEN"))
    monkeypatch.setattr(mock_personal_settings, "create_personal_variable", create)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert create.await_args.args[1] == context.session.user_id
    assert create.await_args.kwargs["value"] == "private-token"
    assert create.await_args.kwargs["secret"] is True
    assert "private-token" not in result.content
    assert "private-token" not in str(context.ask_handler.await_args_list)


async def test_personal_integration_resolves_owned_stored_secret_with_access_approval(monkeypatch, tmp_path) -> None:
    from mato_loop_backend.tools import personal_integrations
    from mato_loop_backend.tools import secrets as tool_secrets

    variable_id = uuid4()
    call = ToolCall("calendar-secret", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": "caldav",
        "changes": {"name": "Calendar", "base_url": "https://calendar.example.com",
                    "username": "ada", "secret_refs": {"password": str(variable_id)}},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(),
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    variable = SimpleNamespace(id=variable_id, label="CALENDAR_PASSWORD", metadata_json={"secret": True})
    lookup = AsyncMock(return_value=variable)
    monkeypatch.setattr(tool_secrets, "get_personal_variable", lookup)
    monkeypatch.setattr(tool_secrets, "personal_variable_value", lambda _variable: "private-password")
    item = IntegrationInstance(
        name="Calendar", integration_type="calendar", adapter_type="caldav",
        config={"base_url": "https://calendar.example.com", "username": "ada"},
    )
    create = AsyncMock(return_value=UserIntegrationSettings(instances=[item]))
    monkeypatch.setattr(personal_integrations.CalDavIntegrationService, "create", create)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert create.await_args.kwargs["password"] == "private-password"
    assert all(used.args[1] == context.session.user_id for used in lookup.await_args_list)
    assert any(request.args[0].capability == "secrets.access" for request in context.ask_handler.await_args_list)
    assert "private-password" not in result.content


async def test_personal_integration_accepts_protected_username(monkeypatch, tmp_path) -> None:
    from mato_loop_backend.tools import personal_integrations

    username_id, password_id = uuid4(), uuid4()
    call = ToolCall("calendar-credentials", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": "caldav",
        "changes": {"name": "Calendar", "base_url": "https://calendar.example.com",
                    "secret_refs": {"username": f"run-secret:{username_id}",
                                    "password": f"run-secret:{password_id}"}},
    })
    context = _context(tmp_path, call)
    context.one_time_secrets = {username_id: "ada", password_id: "private-password"}
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(),
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    item = IntegrationInstance(name="Calendar", integration_type="calendar", adapter_type="caldav",
                               config={"base_url": "https://calendar.example.com", "username": "ada"})
    create = AsyncMock(return_value=UserIntegrationSettings(instances=[item]))
    monkeypatch.setattr(personal_integrations.CalDavIntegrationService, "create", create)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert create.await_args.kwargs["username"] == "ada"
    assert create.await_args.kwargs["password"] == "private-password"


async def test_personal_profile_update_rechecks_policy_after_approval(monkeypatch, tmp_path) -> None:
    call = ToolCall("profile", "customize_matoloop", {
        "action": "update", "area": "user_profile",
        "changes": {"preferred_name": "Ada"},
    })
    context = _context(tmp_path, call)
    allowed = ToolSettings()
    blocked = _tool_settings({"policies": {"settings.user_profile.update": "disabled"}})
    monkeypatch.setattr(
        mock_tools_access, "profile_tool_settings",
        AsyncMock(side_effect=[allowed, blocked]),
    )
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "tool.unavailable"
    context.ask_handler.assert_awaited_once()
    save.assert_not_awaited()


async def test_personal_settings_cannot_bypass_disabled_profile_policy(monkeypatch, tmp_path) -> None:
    call = ToolCall("profile", "customize_matoloop", {
        "action": "update", "area": "user_profile",
        "changes": {"preferred_name": "Ada"},
    })
    context = _context(tmp_path, call)
    settings = _tool_settings({"policies": {"settings.user_profile.update": "disabled"}})
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=settings))
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "tool.unavailable"
    context.ask_handler.assert_not_awaited()
    save.assert_not_awaited()


async def test_personal_settings_validates_scalar_patch_and_rechecks_policy(monkeypatch, tmp_path) -> None:
    call = ToolCall("memory", "customize_matoloop", {
        "action": "update", "area": "memory", "changes": {"enabled": False},
    })
    context = _context(tmp_path, call)
    settings = ToolSettings(private_permissions={"policies": {"settings.personal.update": "ask"}})
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=settings))
    memory = MemorySettings()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=memory))
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert save.await_args.args[1].enabled is False
    assert save.await_args.kwargs["user_id"] == context.session.user_id
    assert context.ask_handler.await_args.args[0].display_items[0].value == ("enabled: False",)

    for value in ({"enabled": "false"}, {"dreaming_remove_policy": "auto"}):
        call.arguments["changes"] = value
        result = await tool_registry.execute(call, context)
        assert result.metadata["errorCode"] == "tool.invalidArguments"
    assert save.await_count == 1

    call.arguments["changes"] = {"enabled": False}
    context.ask_handler.reset_mock()
    monkeypatch.setattr(
        mock_tools_access, "profile_tool_settings",
        AsyncMock(side_effect=[settings, ToolSettings(private_permissions={"policies": {"settings.personal.update": "disabled"}})]),
    )
    result = await tool_registry.execute(call, context)
    assert result.metadata["errorCode"] == "tool.unavailable"
    assert save.await_count == 1


async def test_sonobin_url_error_names_the_writable_field(monkeypatch, tmp_path):
    arguments = PersonalSettingsArguments(action="create", area="integrations", adapter_type="sonobin", changes={
        "name": "Music", "base_url": "http://music.example.test", "secret_refs": {"bearer_token": str(uuid4())},
    })
    monkeypatch.setattr(mock_personal_integrations, "_settings", AsyncMock(return_value=(
        IntegrationSettings(adapter_availability={"sonobin": "full"}), UserIntegrationSettings(),
    )))
    call = ToolCall("sonobin", "customize_matoloop", arguments.model_dump())
    result = await mock_personal_integrations.manage_integrations(arguments, _context(tmp_path, call), AsyncMock())
    assert json.loads(result.content)["error"] == {
        "code": "tool.invalidArguments", "message": describe_error("tool.invalidArguments").message,
        "field": "changes.base_url", "params": {"reason": "invalid_format", "hint": "Use an HTTPS base URL without credentials, query, or fragment."},
    }


async def test_personal_settings_mcp_uses_owned_service_and_secret_reference(monkeypatch, tmp_path) -> None:
    secret_id = uuid4()
    call = ToolCall("mcp", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": "mcp_streamable_http",
        "changes": {"name": "Haus", "endpoint": "https://example.com/mcp",
                    "secret_refs": {"bearer_token": f"run-secret:{secret_id}"}},
    })
    context = _context(tmp_path, call)
    context.one_time_secrets[secret_id] = "private-token"
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(adapter_availability={"mcp_streamable_http": "full"}),
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    server = IntegrationInstance(
        name="Haus", integration_type="mcp", adapter_type="mcp_streamable_http",
        config={"endpoint": "https://example.com/mcp"},
    )
    create = AsyncMock(return_value=server)
    monkeypatch.setattr(mock_personal_integrations.McpIntegrationService, "create", create)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert create.await_args.kwargs["owner_id"] == context.session.user_id
    assert create.await_args.kwargs["token"] == "private-token"
    assert context.one_time_secrets[secret_id] == "private-token"
    assert "private-token" not in result.content
    assert "private-token" not in str(context.ask_handler.await_args.args[0])

    call.arguments["action"] = "delete"
    call.arguments.pop("changes")
    call.arguments["integration_id"] = str(uuid4())
    result = await tool_registry.execute(call, context)
    assert result.metadata["errorCode"] == "integration.notFound"


async def test_personal_integration_failure_preserves_agent_session(monkeypatch, tmp_path):
    from mato_loop_backend.group_access import FULL_ACCESS
    from mato_loop_backend.integrations.mcp.client import McpClientError

    call = ToolCall("mcp", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": "mcp_streamable_http",
        "changes": {"name": "Server", "endpoint": "https://example.com/mcp/"},
    })
    context = _context(tmp_path, call)
    owner_id = context.session.user_id
    make_transient_to_detached(context.session)
    monkeypatch.setattr(mock_personal_integrations, "group_access", AsyncMock(return_value=FULL_ACCESS))
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(adapter_availability={"mcp_streamable_http": "full"}),
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    monkeypatch.setattr(mock_personal_integrations.McpIntegrationService, "create",
                        AsyncMock(side_effect=McpClientError("mcp.endpointNotFound")))
    async with AsyncSession(expire_on_commit=False) as db:
        db.add(context.session)
        monkeypatch.setattr(db, "get", AsyncMock(return_value=None))
        context.db = db
        result = await tool_registry.execute(call, context)
        assert (result.metadata["errorCode"], context.session.user_id) == ("mcp.endpointNotFound", owner_id)


async def test_personal_settings_mcp_update_keeps_owner_and_existing_connection(monkeypatch, tmp_path) -> None:
    server = IntegrationInstance(
        name="Haus", integration_type="mcp", adapter_type="mcp_streamable_http",
        config={"endpoint": "https://example.com/mcp"}, enabled=True,
    )
    call = ToolCall("mcp-update", "customize_matoloop", {
        "action": "update", "area": "integrations", "integration_id": str(server.id),
        "changes": {"name": "Zuhause", "enabled": False},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(adapter_availability={"mcp_streamable_http": "full"}),
        UserIntegrationSettings: UserIntegrationSettings(instances=[server]),
    }[model]))
    updated = server.model_copy(update={"name": "Zuhause", "enabled": False})
    update = AsyncMock(return_value=updated)
    monkeypatch.setattr(mock_personal_integrations.McpIntegrationService, "update", update)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert update.await_args.args[1] == server.id
    assert update.await_args.kwargs["owner_id"] == context.session.user_id
    assert update.await_args.kwargs["endpoint"] == "https://example.com/mcp"
    assert update.await_args.kwargs["token"] is None
    assert update.await_args.kwargs["enabled"] is False
    scope = json.loads(context.ask_handler.await_args.args[0].resource_scope)
    assert scope["userId"] == str(context.session.user_id)
    assert scope["integrationId"] == str(server.id)


@pytest.mark.parametrize("blocked_by_group", [False, True])
async def test_personal_settings_refuses_disabled_mcp_before_network_access(monkeypatch, tmp_path, blocked_by_group) -> None:
    from mato_loop_backend.group_access import GroupAccess

    settings = IntegrationSettings(adapter_availability={"mcp_streamable_http": "disabled"})
    if blocked_by_group:
        settings = IntegrationSettings()
        access = GroupAccess(personalIntegrations=True, personalMcp=False)
        monkeypatch.setattr(mock_personal_integrations, "group_access", AsyncMock(return_value=access))
    call = ToolCall("mcp", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": "mcp_streamable_http",
        "changes": {"name": "Haus", "endpoint": "https://example.com/mcp"},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kwargs: {
        IntegrationSettings: settings,
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    create = AsyncMock()
    monkeypatch.setattr(mock_personal_integrations.McpIntegrationService, "create", create)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "integration.personalAdapterDisabled"
    create.assert_not_awaited()


@pytest.mark.parametrize("adapter_type,kind,config,credential", [
    ("searxng", "search", {"base_url": "https://search.example.com"}, None),
    ("caldav", "calendar", {"base_url": "https://calendar.example.com", "username": "ada"}, "password"),
    ("imap_smtp", "mail", {"imap_host": "mail.example.com", "imap_port": 993, "imap_security": "tls", "smtp_host": "mail.example.com", "smtp_port": 465, "smtp_security": "tls", "username": "ada", "from_address": "ada@example.com"}, "password"),
    ("tbs-desk", "support", {"base_url": "https://support.example.com", "username": "ada"}, "password"),
    ("bookstack", "knowledge", {"base_url": "https://books.example.com"}, "token_id"),
    ("mealie", "recipes", {"base_url": "https://recipes.example.com"}, "token"),
    ("paperless", "documents", {"base_url": "https://paperless.example.test"}, "token"),
    ("arcane", "infrastructure", {"base_url": "https://arcane.example.com"}, "api_key"),
    ("sonobin", "music", {"base_url": "https://music.example.com"}, "bearer_token"),
    ("openscad", "openscad", {"execution_agent_id": str(uuid4()), "binary_path": "/usr/bin/openscad"}, None),
    ("opencode", "coding", {"base_url": "https://coding.example.com", "username": "opencode"}, None),
    ("browser", "browser", {"execution_agent_id": str(uuid4())}, None),
    ("mcp_streamable_http", "mcp", {"endpoint": "https://example.com/mcp"}, None),
])
async def test_personal_integration_create_dispatches_to_owned_service(
    monkeypatch, tmp_path, adapter_type, kind, config, credential,
) -> None:
    from mato_loop_backend.tools import personal_integrations

    secret_id = uuid4()
    secret_refs = ({credential: f"run-secret:{secret_id}"} if credential else {})
    if adapter_type == "bookstack":
        secret_refs["token_secret"] = f"run-secret:{secret_id}"
    call = ToolCall("integration-create", "customize_matoloop", {
        "action": "create", "area": "integrations", "adapter_type": adapter_type,
        "changes": {"name": "Home", **config, **({"secret_refs": secret_refs} if secret_refs else {})},
    })
    context = _context(tmp_path, call)
    context.one_time_secrets[secret_id] = "protected-value"
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(adapter_availability={adapter_type: "full"}),
        UserIntegrationSettings: UserIntegrationSettings(),
    }[model]))
    instance = IntegrationInstance(
        name="Home", integration_type=kind, adapter_type=adapter_type,
        config={key: value for key, value in config.items() if key != "execution_agent_id"},
        execution_agent_id=UUID(config["execution_agent_id"]) if "execution_agent_id" in config else None,
    )
    create = AsyncMock(return_value=(
        instance if adapter_type in {"sonobin", "mcp_streamable_http"}
        else UserIntegrationSettings(instances=[instance])
    ))
    monkeypatch.setattr(personal_integrations._SERVICES[adapter_type], "create", create)

    result = await tool_registry.execute(call, context)

    if adapter_type == "searxng":
        assert result.metadata["errorCode"] == "integration.personalAdapterDisabled"
        create.assert_not_awaited()
        return
    assert not result.is_error, result.content
    assert create.await_count == 1
    assert create.await_args.kwargs.get("owner_id", create.await_args.kwargs.get("user_id")) == context.session.user_id
    assert "protected-value" not in result.content


async def test_personal_integration_update_preserves_credentials_and_rechecks_changes(monkeypatch, tmp_path) -> None:
    from mato_loop_backend.tools import personal_integrations

    item = IntegrationInstance(
        name="Kalender", integration_type="calendar", adapter_type="caldav",
        config={"base_url": "https://calendar.example.com", "username": "ada"},
        credential_id=uuid4(),
    )
    call = ToolCall("calendar-update", "customize_matoloop", {
        "action": "update", "area": "integrations", "integration_id": str(item.id),
        "changes": {"name": "Privater Kalender"},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    personal = UserIntegrationSettings(instances=[item])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(),
        UserIntegrationSettings: personal,
    }[model]))
    update = AsyncMock(return_value=UserIntegrationSettings(instances=[item]))
    monkeypatch.setattr(personal_integrations.CalDavIntegrationService, "update", update)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert update.await_args.kwargs["password"] is None
    assert update.await_args.kwargs["owner_id"] == context.session.user_id

    async def resolve_secrets(_context, _references):
        personal.instances = [item.model_copy(update={"config": {
            **item.config, "base_url": "https://new-calendar.example.com",
        }})]
        return {"password": "new-password"}

    monkeypatch.setattr(personal_integrations, "resolve_secret_refs", resolve_secrets)
    call.arguments["changes"] = {"secret_refs": {"password": str(uuid4())}}
    result = await tool_registry.execute(call, context)
    assert result.metadata["errorCode"] == "integration.changed"


async def test_personal_integration_delete_disabled_existing_entry(monkeypatch, tmp_path) -> None:
    from mato_loop_backend.tools import personal_integrations

    item = IntegrationInstance(
        name="Kalender", integration_type="calendar", adapter_type="caldav",
        config={"base_url": "https://calendar.example.com", "username": "ada"},
    )
    call = ToolCall("calendar-delete", "customize_matoloop", {
        "action": "delete", "area": "integrations", "integration_id": str(item.id),
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(adapter_availability={"caldav": "disabled"}),
        UserIntegrationSettings: UserIntegrationSettings(instances=[item]),
    }[model]))
    delete = AsyncMock()
    monkeypatch.setattr(personal_integrations.CalDavIntegrationService, "delete", delete)

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    delete.assert_awaited_once_with(ANY, item.id, owner_id=context.session.user_id)


async def test_personal_search_selection_is_not_available(monkeypatch, tmp_path) -> None:
    call = ToolCall("search-selection", "customize_matoloop", {
        "action": "update", "area": "integrations", "adapter_type": "search_selection",
        "changes": {"primary_provider": "searxng:missing"},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "integration.personalAdapterDisabled"
    save.assert_not_awaited()


async def test_personal_calendar_default_requires_discovered_owned_resource(monkeypatch, tmp_path) -> None:
    from mato_loop_backend.integrations.caldav import service as caldav_service
    from mato_loop_backend.integrations.contracts import IntegrationResource
    from mato_loop_backend.settings import UserToolSettings
    from mato_loop_backend.tools import personal_integrations

    item = IntegrationInstance(
        name="Kalender", integration_type="calendar", adapter_type="caldav",
        config={"base_url": "https://calendar.example.com", "username": "ada"},
        credential_id=uuid4(),
    )
    call = ToolCall("default-calendar", "customize_matoloop", {
        "action": "update", "area": "integrations", "adapter_type": "caldav_defaults",
        "integration_id": str(item.id),
        "changes": {"default_resource_key": f"calendar:{'a' * 32}"},
    })
    context = _context(tmp_path, call)
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, model, **_kw: {
        IntegrationSettings: IntegrationSettings(),
        UserIntegrationSettings: UserIntegrationSettings(instances=[item]),
    }[model]))
    monkeypatch.setattr(caldav_service, "load_credential", AsyncMock(return_value=SimpleNamespace(kind="caldav.password")))
    monkeypatch.setattr(caldav_service, "read_credential", lambda _record: {"password": "hidden"})
    monkeypatch.setattr(caldav_service, "integration_adapter", lambda *_args: SimpleNamespace(
        resource_loader=True,
        resources=AsyncMock(return_value=(
            IntegrationResource(key=f"calendar:{'b' * 32}", label="Anderer Kalender"),
        )),
    ))
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)
    monkeypatch.setattr(personal_integrations, "_load_tools", AsyncMock(return_value=UserToolSettings()))

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "validation.invalidChoice"
    save.assert_not_awaited()

    call.arguments["changes"] = {"default_resource_key": f"calendar:{'b' * 32}"}
    result = await tool_registry.execute(call, context)
    assert not result.is_error
    assert save.await_args.args[1].default_calendar.calendar_key == f"calendar:{'b' * 32}"
    assert save.await_args.args[1].resource_labels[str(item.id)] == {
        f"calendar:{'b' * 32}": "Anderer Kalender"
    }
    assert save.await_args.kwargs["user_id"] == context.session.user_id


@pytest.mark.parametrize("area", ["memory", "skills"])
async def test_personal_settings_permissions_bind_to_session_owner(tmp_path, area) -> None:
    call = ToolCall("settings", "customize_matoloop", {"action": "get", "area": area})
    context = _context(tmp_path, call)
    for request in (
        personal_settings_permission(uuid4(), area, "get"),
        personal_settings_permission(context.session.user_id, area, "get"),
    ):
        decision = await PermissionPolicy.evaluate(
            context.db, context.session, request, context.root_files, ToolExecutionPolicy.AUTO
        )
        assert decision == (
            PermissionDecision.ALLOW
            if str(context.session.user_id) in request.resource_scope
            else PermissionDecision.DENY
        )


def test_update_user_profile_requires_a_field_and_rejects_blank_values() -> None:
    arguments_model = UpdateUserProfileArguments

    with pytest.raises(ValidationError):
        arguments_model.model_validate({})
    with pytest.raises(ValidationError):
        arguments_model.model_validate({"preferred_name": "   "})
    with pytest.raises(ValidationError):
        arguments_model.model_validate({"full_name": "   "})
    assert arguments_model.model_validate({"preferred_name": None}).preferred_name is None
    assert arguments_model.model_validate({"full_name": None}).full_name is None


@pytest.mark.parametrize("project_scope", [False, True])
async def test_save_skill_uses_user_scoped_approval_and_persistence(
    monkeypatch, tmp_path, project_scope, skill_library
) -> None:
    tool_settings = ToolSettings()
    skills = SkillsSettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {ToolSettings: tool_settings, SkillsSettings: skills}.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="build-skill",
        name="save_skill",
        arguments={"path": "api-research"},
    )
    context = _context(tmp_path, call)
    storage = context.root_files.session_storage
    storage.register_owner(context.session.id, context.session.user_id)
    if project_scope:
        context.session.project_id = uuid4()
        storage.move_session(context.session.id, None, context.session.project_id)
    context.root_files = RootFileService(
        context.session.id,
        project_id=context.session.project_id,
        session_storage=storage,
        run_id=context.run_id,
        user_id=context.session.user_id,
        user_quota_bytes=17 * 1024 * 1024,
        max_editable_text_bytes=321 * 1024,
    )
    ui_files = RootFileService(
        context.session.id,
        project_id=context.session.project_id,
        session_storage=storage,
    )
    context.root_files.write_file("session", "agent-private.txt", "unfinished work")
    draft_services = []

    def approval_files(*args, **kwargs):
        service = RootFileService(*args, **kwargs)
        draft_services.append(service)
        return service

    _mock_value = approval_files
    for _mock_target in (mock_tools_skills, mock_files_access,):
        monkeypatch.setattr(_mock_target, 'RootFileService', _mock_value)
    context.root_files.create_directory("session", "api-research")
    context.root_files.write_file("session", "api-research/SKILL.md", skill_md("api-research", "Use when an API must be queried.", "Call the available API tool and validate its response.").decode())

    async def approve_edited_draft(request):
        if request.capability == "session.files.read":
            return PermissionDecision.ALLOW
        draft_file = request.approval_details["draftFile"]
        assert context.root_files.run_id == context.run_id
        assert (
            parse_skill_md(
                ui_files.read_bytes(
                    "session",
                    draft_file["path"],
                    limit=MAX_SKILL_BYTES,
                )
            )[0]["name"]
            == "api-research"
        )
        assert ui_files.list_revisions("agent-private.txt") == ()
        edited = skill_md("api-checks", "Use when an API response must be checked.", "Call the available API tool and verify its response.").decode()
        original = ui_files.read_bytes("session", draft_file["path"], limit=MAX_SKILL_BYTES)
        ui_files.replace_text_file(
            "session",
            draft_file["path"],
            edited,
            hashlib.sha256(original).hexdigest(),
        )
        draft = request.approval_details["skillDraft"]
        context.approval_resolution["expected_revision"] = read_draft(ui_files, draft["path"], draft["executablePaths"]).revision
        return PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=approve_edited_draft)

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload["name"] == "api-checks"
    assert payload["effectiveFrom"] == "next_run"
    assert len(skills.skills) == 1
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "skills.write"
    assert request.resource_type == "skill_collection"
    assert request.resource_scope == str(context.session.user_id)
    assert request.approval_details["skillPreview"]["name"] == "api-research"
    draft_file = request.approval_details["draftFile"]
    assert draft_file["path"].startswith("skill-drafts/")
    draft_bytes = ui_files.read_bytes(
        "session", draft_file["path"], limit=MAX_SKILL_BYTES
    )
    assert (
        context.approval_resolution["expected_revision"] == skills.skills[0].revision
    )
    assert skills.skills[0].name == parse_skill_md(draft_bytes)[0]["name"]
    assert draft_file["initialRevision"] != context.approval_resolution["expected_revision"]
    assert len(draft_services) == 1
    assert draft_services[0].run_id is None
    assert draft_services[0].root_identity("session") == context.root_files.root_identity("session")
    assert draft_services[0].user_quota_bytes == context.root_files.user_quota_bytes
    assert draft_services[0].max_editable_text_bytes == context.root_files.max_editable_text_bytes
    assert len(ui_files.list_revisions(draft_file["path"])) == 2
    assert ui_files.list_revisions("agent-private.txt") == ()
    context.root_files.write_file("session", "after-approval.txt", "run remains open")
    save.assert_awaited_once()


@pytest.mark.parametrize(("policy", "decision", "error"), [
    ("disabled", PermissionDecision.ALLOW, "tool.unavailable"),
    ("ask", PermissionDecision.USER_DENIED, "permission.denied"),
    ("ask", PermissionDecision.ALLOW, None),
])
async def test_save_skill_authorizes_source_directory_before_reading(monkeypatch, tmp_path, skill_library, policy, decision, error):
    settings = _tool_settings({"policies": {"session.files.read": policy}})
    skills = SkillsSettings()
    context = _context(tmp_path, ToolCall("save", "save_skill", {"path": "package"}))
    _set_profile_settings(context, settings)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **kwargs: skills if kind is SkillsSettings else settings if kind is ToolSettings else kind()))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    context.root_files.create_directory("session", "package")
    context.root_files.write_file("session", "package/SKILL.md", skill_md("package", "API reference", "Read the API documentation.").decode())
    read = Mock(wraps=mock_tools_skills.read_draft)
    monkeypatch.setattr(mock_tools_skills, "read_draft", read)

    async def authorize(request):
        if request.capability == "session.files.read":
            read.assert_not_called()
            assert json.loads(request.resource_scope) == {"identity": context.root_files.root_identity("session"), "path": "package", "root": "session"}
            return decision
        return PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=authorize)
    toolset = tool_registry.effective(context.integration_settings, tool_settings=settings)
    result = await toolset.execute(context.tool_call, context)
    assert (result.metadata.get("errorCode"), len(skills.skills)) == (error, 0 if error else 1)
    if error:
        read.assert_not_called()


@pytest.mark.parametrize("disabled_at", ["start", "approval"])
async def test_save_skill_obeys_personal_gate_before_reading_and_after_approval(monkeypatch, tmp_path, disabled_at, default_group_for_unit_doubles):
    default_group_for_unit_doubles(skills=disabled_at != "start")
    personal = SkillsSettings()
    async def load(_db, model, **_kwargs):
        return personal if model is SkillsSettings else model()
    monkeypatch.setattr(SettingsStore, "load", load)
    context = _context(tmp_path, ToolCall(id="blocked-skill", name="save_skill", arguments={"path": "workflow"}))
    context.db.get.return_value = SimpleNamespace(is_admin=False)
    if disabled_at != "start":
        context.root_files.create_directory("session", "workflow")
        context.root_files.write_file("session", "workflow/SKILL.md", skill_md("workflow", "Use for tasks.", "Check results.").decode())
    async def approve(_request):
        if _request.capability == "skills.write":
            default_group_for_unit_doubles(skills=False)
        return PermissionDecision.ALLOW
    context.ask_handler = AsyncMock(side_effect=approve)
    result = await tool_registry.execute(context.tool_call, context)
    assert (result.metadata.get("errorCode"), personal.skills) == ("skill.personalDisabled", [])


async def test_save_skill_rejects_a_draft_changed_after_approval(monkeypatch, tmp_path) -> None:
    skills = SkillsSettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {ToolSettings: ToolSettings(), SkillsSettings: skills}.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="build-stale-skill",
        name="save_skill",
        arguments={"path": "api-research"},
    )
    context = _context(tmp_path, call)
    ui_files = context.root_files
    context.root_files = RootFileService(
        context.session.id,
        session_storage=ui_files.session_storage,
        run_id=context.run_id,
    )
    context.root_files.write_file("session", "agent-private.txt", "unfinished work")
    context.root_files.create_directory("session", "api-research")
    context.root_files.write_file("session", "api-research/SKILL.md", skill_md("api-research", "Use for API research.", "Call the available API tool.").decode())

    async def approve_then_change(request):
        if request.capability == "session.files.read":
            return PermissionDecision.ALLOW
        draft = request.approval_details["draftFile"]
        initial = ui_files.read_bytes(
            "session", draft["path"], limit=MAX_SKILL_BYTES
        )
        context.approval_resolution["expected_revision"] = draft["initialRevision"]
        ui_files.write_file(
            "session",
            draft["path"],
            skill_md("changed", "Changed", "Changed").decode(),
            mode="replace",
            expected_sha256=hashlib.sha256(initial).hexdigest(),
        )
        return PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=approve_then_change)

    result = await tool_registry.execute(call, context)

    assert result.is_error
    assert result.metadata["errorCode"] == "file.changed"
    assert skills.skills == []
    assert ui_files.list_revisions("agent-private.txt") == ()
    context.root_files.write_file("session", "after-approval.txt", "run remains open")
    save.assert_not_awaited()


async def test_edit_skill_reuses_draft_approval_and_preserves_target(
    monkeypatch, tmp_path, skill_library
) -> None:
    existing = SkillDefinition(
        name="songfinder",
        description="Findet Songs.",
        instructions="Suche breit und prüfe Quellen.",
    )
    skills = SkillsSettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {ToolSettings: ToolSettings(), SkillsSettings: skills}.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="edit-skill",
        name="edit_skill",
        arguments={
            "skill_id": str(existing.id),
        },
    )
    context = _context(tmp_path, call)
    context.root_files = RootFileService(
        context.session.id, session_storage=context.root_files.session_storage, run_id=context.run_id,
    )
    skills.skills = [store_skill(existing, context.session.user_id)]
    source_package = SkillPackage({
        "SKILL.md": SkillFile(skill_md(existing.name, existing.description, existing.instructions, {"metadata": {"vendor": "kept"}})),
        "references/api.md": SkillFile(b"GET /items"),
        "scripts/check.py": SkillFile(b"print('check')", executable=True),
        "assets/logo.bin": SkillFile(b"\x00\xff"),
    })
    existing.revision = skills.skills[0].revision = skill_library.publish(context.session.user_id, existing.id, source_package)
    context.skill_state.catalog[existing.id] = existing.model_copy(deep=True)
    prepared = json.loads((await tool_registry.execute(call, context)).content)
    path = prepared["path"] + "/SKILL.md"
    content = context.root_files.read_bytes("session", path, limit=MAX_SKILL_BYTES)
    updated_document = content.decode().replace(existing.description, "Immer bei einer Suche anhand von Lyrics verwenden.")
    context.root_files.write_file("session", path, updated_document, mode="replace", expected_sha256=hashlib.sha256(content).hexdigest())
    context.root_files.write_file("session", prepared["path"] + "/references/api.md", "GET /v2/items", mode="replace", expected_sha256=hashlib.sha256(b"GET /items").hexdigest())
    call = ToolCall("save-edit", "save_skill", {"path": prepared["path"], "skill_id": str(existing.id), "expected_revision": prepared["expected_revision"], "executable_paths": prepared["executable_paths"]})
    context.tool_call = call
    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload == {
        "id": str(existing.id),
        "name": "songfinder",
        "scope": "personal",
        "effectiveFrom": "next_run",
        "updated": True,
    }
    assert len(skills.skills) == 1
    assert skills.skills[0].id == existing.id
    updated = await SkillService.get(context.db, context.session.user_id, existing.id, "personal")
    assert updated.description.startswith("Immer bei")
    assert updated.instructions == existing.instructions
    assert (await SkillService.package(updated)).files == {**source_package.files, "SKILL.md": SkillFile(updated_document.encode()), "references/api.md": SkillFile(b"GET /v2/items")}
    assert not context.skill_state.active
    request = context.ask_handler.await_args.args[0]
    assert request.action_kind == "edit_skill"
    assert request.resource_type == "skill"
    assert request.resource_scope == str(existing.id)
    assert request.approval_details["skillTarget"] == {
        "id": str(existing.id),
        "name": "songfinder",
        "scope": "personal",
    }
    save.assert_awaited_once()


async def test_edit_skill_rejects_parallel_target_change(monkeypatch, tmp_path, skill_library) -> None:
    existing = SkillDefinition(
        name="songfinder",
        description="Findet Songs.",
        instructions="Suche breit.",
    )
    skills = SkillsSettings()

    async def load_settings(_db, settings_type, **_kwargs):
        return {ToolSettings: ToolSettings(), SkillsSettings: skills}.get(settings_type, settings_type())

    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load_settings))
    monkeypatch.setattr(SettingsStore, "save", save)
    call = ToolCall(
        id="edit-stale-skill",
        name="edit_skill",
        arguments={
            "skill_id": str(existing.id),
        },
    )
    context = _context(tmp_path, call)
    skills.skills = [store_skill(existing, context.session.user_id)]
    context.skill_state.catalog[existing.id] = existing.model_copy(deep=True)
    prepared = json.loads((await tool_registry.execute(call, context)).content)
    call = ToolCall("save-stale", "save_skill", {"path": prepared["path"], "skill_id": str(existing.id), "expected_revision": prepared["expected_revision"]})
    context.tool_call = call

    async def approve_after_parallel_change(_request):
        if _request.capability == "session.files.read":
            return PermissionDecision.ALLOW
        skills.skills[0] = store_skill(existing.model_copy(update={"description": "Parallel geändert."}), context.session.user_id)
        return PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=approve_after_parallel_change)

    result = await tool_registry.execute(call, context)

    assert result.is_error
    assert result.metadata["errorCode"] == "skill.changed"
    assert (await SkillService.get(context.db, context.session.user_id, existing.id, "personal")).description == "Parallel geändert."
    save.assert_not_awaited()


async def test_customize_skill_respects_approval_and_updates_current_catalog(
    monkeypatch, tmp_path, skill_library
) -> None:
    skill_id = GITHUB_REPO_OPS_SKILL_ID
    update = ToolCall("enable", "customize_matoloop", {
        "action": "update", "area": "skills", "changes": {"skill_id": str(skill_id), "enabled": True},
    })
    context = _context(tmp_path, update, decision=PermissionDecision.DENY)
    context.tool_settings._agent_profile = plan_profile()
    context.tool_settings.private_permissions.policies["settings.personal.update"] = "auto"
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    instance, personal = InstanceSkillsSettings(), SkillsSettings()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(
        side_effect=lambda _db, kind, **_kw: {InstanceSkillsSettings: instance, SkillsSettings: personal}[kind]
    ))
    monkeypatch.setattr(SettingsStore, "load_optional", SettingsStore.load)
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)
    get = ToolCall("list-skills", "customize_matoloop", {"action": "get", "area": "skills"})
    context.tool_settings.private_permissions.policies["settings.personal.read"] = "auto"
    listed = json.loads((await tool_registry.execute(get, context)).content)["skills"]
    assert {"id": str(skill_id), "name": "github-repo-ops", "enabled": False} in listed
    unrelated = ToolCall("memory", "customize_matoloop", {"action": "update", "area": "memory", "changes": {"enabled": False}})
    assert (await tool_registry.execute(unrelated, context)).metadata["errorCode"] == "tool.unavailable"

    denied = await tool_registry.execute(update, context)
    assert denied.metadata["errorCode"] == "permission.denied"
    save.assert_not_awaited()
    assert skill_id not in context.skill_state.catalog

    context.ask_handler.return_value = PermissionDecision.ALLOW
    assert not (await tool_registry.execute(update, context)).is_error
    assert save.await_args.kwargs["user_id"] == context.session.user_id
    assert not next(skill for skill in instance.skills if skill.id == skill_id).enabled
    load = ToolCall("load-skill", "load_skill", {"skill_id": str(skill_id)})
    assert json.loads((await tool_registry.execute(load, context)).content)["loaded"] is True

    update.arguments["changes"]["enabled"] = False
    assert not (await tool_registry.execute(update, context)).is_error
    assert (await tool_registry.execute(load, context)).metadata["errorCode"] == "skill.notFound"


async def test_load_skill_activates_snapshot_without_returning_instructions(
    monkeypatch, tmp_path, skill_library
) -> None:
    skill = SkillDefinition(
        name="api-research",
        description="Use when an API must be queried.",
        instructions="Call the available API tool.",
    )
    call = ToolCall(
        id="load-skill",
        name="load_skill",
        arguments={"skill_id": str(skill.id)},
    )
    context = _context(tmp_path, call)
    personal = SkillsSettings(skills=[store_skill(skill, context.session.user_id)])
    context.skill_state.catalog[skill.id] = skill
    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **_kw: personal if kind is SkillsSettings else kind())
    )

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert context.skill_state.active[skill.id].instructions == skill.instructions
    assert context.skill_state.active[skill.id] is not skill
    assert skill.instructions not in result.content
    assert result.metadata["skillLoad"] == {"ownerId": str(context.session.user_id)}
    context.ask_handler.assert_not_awaited()


async def test_load_skill_reloads_changed_revision_in_same_run(monkeypatch, tmp_path, skill_library):
    skill = SkillDefinition(name="api-research", description="Query an API.", instructions="Old instructions.")
    call = ToolCall("load-skill", "load_skill", {"skill_id": str(skill.id)})
    context = _context(tmp_path, call)
    personal = SkillsSettings(skills=[store_skill(skill, context.session.user_id)])
    context.skill_state.catalog[skill.id] = skill
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(
        side_effect=lambda _db, kind, **_kw: personal if kind is SkillsSettings else kind(),
    ))
    first = json.loads((await tool_registry.execute(call, context)).content)
    updated = skill.model_copy(update={"instructions": "Use the new API."})
    personal.skills[:] = [store_skill(updated, context.session.user_id)]
    second = json.loads((await tool_registry.execute(call, context)).content)
    assert second["revision"] == updated.revision
    assert first["revision"] != second["revision"]
    assert context.skill_state.active[skill.id].instructions == "Use the new API."


async def test_load_skill_auto_to_ask_policy_transition_blocks(
    monkeypatch, tmp_path
) -> None:
    skill = SkillDefinition(
        name="API research",
        description="Use when an API must be queried.",
        instructions="Call the available API tool.",
    )
    tool_loads = iter([
        _tool_settings({"policies": {"skills.load": "auto"}}),
        _tool_settings({"policies": {"skills.load": "ask"}}),
    ])
    monkeypatch.setattr(
        SettingsStore,
        "load",
        AsyncMock(
            side_effect=lambda _db, kind, **_kw: next(tool_loads) if kind is ToolSettings else kind()
        ),
    )
    call = ToolCall(
        id="load-transition",
        name="load_skill",
        arguments={"skill_id": str(skill.id)},
    )
    context = _context(tmp_path, call)
    profile_loads = iter(
        [
            _tool_settings({"policies": {"skills.load": "auto"}}),
            _tool_settings({"policies": {"skills.load": "ask"}}),
        ]
    )

    async def load_optional(_db, settings_type, **_kwargs):
        if settings_type is not AgentProfilesSettings:
            return None
        return AgentProfilesSettings.model_validate(
            _settings_record(next(profile_loads))
        )

    monkeypatch.setattr(
        SettingsStore, "load_optional", AsyncMock(side_effect=load_optional)
    )
    context.skill_state.catalog[skill.id] = skill

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "tool.unavailable"}
    assert not context.skill_state.active
    context.ask_handler.assert_not_awaited()


async def test_load_skill_ask_policy_uses_the_user_skill_collection(
    monkeypatch, tmp_path, skill_library
) -> None:
    skill = SkillDefinition(
        name="api-research",
        description="Use when an API must be queried.",
        instructions="Call the available API tool.",
    )
    settings = _tool_settings(
        {"policies": {"skills.load": "ask"}}
    )
    call = ToolCall(
        id="load-ask",
        name="load_skill",
        arguments={"skill_id": str(skill.id)},
    )
    context = _context(tmp_path, call)
    personal = SkillsSettings(skills=[store_skill(skill, context.session.user_id)])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **_kw: settings if kind is ToolSettings else personal if kind is SkillsSettings else kind()))
    _set_profile_settings(context, settings)
    context.skill_state.catalog[skill.id] = skill

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "skills.load"
    assert request.resource_type == "skill_collection"
    assert request.resource_scope == str(context.session.user_id)


@pytest.mark.parametrize("case", ["allowed", "not-admin", "revoked", "changed-script"])
async def test_global_skill_creation_binds_admin_scope_and_complete_package(monkeypatch, tmp_path, skill_library, case):
    from mato_loop_backend.models import UserAccount

    call = ToolCall("global-skill", "save_skill", {"path": "global-workflow", "scope": "instance"})
    context = _context(tmp_path, call)
    user = UserAccount(id=context.session.user_id, username="owner", password_hash="hash", is_admin=case != "not-admin", is_active=True)
    context.db.scalar.return_value = user
    instance = InstanceSkillsSettings()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **kwargs: instance if kind is InstanceSkillsSettings else kind()))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(return_value=None))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    context.root_files.create_directory("session", "global-workflow")
    context.root_files.create_directory("session", "global-workflow/scripts")
    context.root_files.write_file("session", "global-workflow/SKILL.md", skill_md("global-workflow", "Shared workflow", "Run scripts/run.py.").decode())
    context.root_files.write_file("session", "global-workflow/scripts/run.py", "print('reviewed')")

    async def approve(request):
        if request.capability == "session.files.read":
            return PermissionDecision.ALLOW
        assert request.approval_details["skillPreview"]["scope"] == "instance"
        assert request.resource_scope == f"instance:{context.session.user_id}"
        if case == "revoked":
            user.is_admin = False
        if case == "changed-script":
            path = request.approval_details["skillDraft"]["path"] + "/scripts/run.py"
            content = context.root_files.read_bytes("session", path, limit=1000)
            context.root_files.write_file("session", path, "print('changed')", mode="replace", expected_sha256=hashlib.sha256(content).hexdigest())
        return PermissionDecision.ALLOW

    context.ask_handler = AsyncMock(side_effect=approve)
    result = await tool_registry.execute(call, context)
    if case == "allowed":
        assert json.loads(result.content)["scope"] == "instance"
        assert instance.skills[-1].name == "global-workflow"
    else:
        assert result.metadata["errorCode"] == ("file.changed" if case == "changed-script" else "auth.adminRequired")
        SettingsStore.save.assert_not_awaited()


async def test_multiple_skills_remain_active_with_readable_resource_paths(monkeypatch, tmp_path, skill_library):
    context = _context(tmp_path, ToolCall("first", "load_skill", {}))
    context.session.parent_session_id = uuid4()
    context.check_permission = AsyncMock(return_value=PermissionDecision.ALLOW)
    context.ask_handler.return_value = PermissionDecision.ASK
    definitions = [SkillDefinition(name=name, description=name, instructions=f"Use {name}.") for name in ("first", "second")]
    personal = SkillsSettings(skills=[store_skill(item, context.session.user_id) for item in definitions])
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **kwargs: personal if kind is SkillsSettings else kind()))
    context.skill_state.catalog = {item.id: item for item in definitions}
    for item in definitions:
        call = ToolCall(item.name, "load_skill", {"skill_id": str(item.id)})
        context.tool_call = call
        result = await tool_registry.execute(call, context)
        assert not result.is_error
        read = ToolCall("reference", "read_skill_file", {"skill_id": str(item.id), "path": "SKILL.md"})
        context.tool_call = read
        result = await tool_registry.execute(read, context)
        assert item.instructions in json.loads(result.content)["text"]
    assert set(context.skill_state.active) == {item.id for item in definitions}
    context.ask_handler.assert_awaited_with(ANY, check_only=True)
    assert all(call.kwargs == {"check_only": True} for call in context.ask_handler.await_args_list)
    assert all(entry.name != "skills" for entry in context.root_files.list_entries("session", ".").entries)


async def test_native_schema_does_not_grant_execution():
    settings = ToolSettings(tool_availability={"question": False})
    effective = tool_registry.effective(IntegrationSettings(), tool_settings=settings)
    schemas = tool_registry.native_schemas(frozenset({"question"}))
    schemas[0]["parameters"]["properties"].clear()
    assert "questions" in tool_registry.native_schemas(frozenset({"question"}))[0]["parameters"]["properties"]
    result = await effective.execute(ToolCall("disabled", "question", {}), Mock())
    assert ([schema["name"] for schema in schemas], result.metadata) == (
        ["question"], {"errorCode": "tool.unavailable"},
    )


@pytest.mark.parametrize(
    ("call", "expected_error"),
    [
        (
            ToolCall(id="unknown", name="missing", arguments={}),
            {
                "code": "tool.unknown",
                "message": "Unknown tool. Check its exact name in the available tools.",
            },
        ),
        (
            ToolCall(id="invalid", name="example", arguments={"unexpected": True}),
            {
                "code": "tool.invalidArguments",
                "field": "value",
                "message": (
                    "The tool arguments are invalid. Inspect error.field and error.params.reason and retry with "
                    "arguments that match the tool schema."
                ),
                "params": {"reason": "missing"},
            },
        ),
    ],
)
async def test_tool_registry_returns_stable_errors_for_unknown_tools_and_invalid_arguments(
    call: ToolCall, expected_error: dict[str, str]
) -> None:
    result = await ToolRegistry([_definition()]).execute(call, Mock())

    assert result.metadata == {
        "errorCode": expected_error["code"],
        **({"argumentsRejected": True} if expected_error["code"] == "tool.invalidArguments" else {}),
    }
    assert json.loads(result.content) == {"error": expected_error}


@pytest.mark.parametrize(
    ("name", "arguments", "resource_type"),
    [
        ("session_read", {}, "session"),
        ("session_browse", {}, "session_collection"),
        ("session_browse", {"view": "work"}, "session_collection"),
        ("session_search", {"query": "vertraulich"}, "session_collection"),
    ],
)
async def test_session_tools_require_permission_before_reading_session_data(
    tmp_path, name: str, arguments: dict, resource_type: str
) -> None:
    call = ToolCall(id="call", name=name, arguments=arguments)
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    request = context.ask_handler.await_args.args[0]
    assert request.resource_type == resource_type
    context.db.get.assert_not_awaited()
    context.db.execute.assert_not_awaited()
    context.db.scalars.assert_not_awaited()
    context.db.scalar.assert_not_awaited()


@pytest.mark.parametrize("target_id", [None, uuid4(), "child"])
async def test_session_read_uses_current_or_explicit_target_session(tmp_path, target_id) -> None:
    child = target_id == "child"
    if child:
        target_id = uuid4()
    arguments = {} if target_id is None else {"session_id": str(target_id)}
    call = ToolCall(id="read", name="session_read", arguments=arguments)
    context = _context(tmp_path, call)
    expected_id = target_id or context.session.id
    target = ChatSession(
        id=expected_id,
        user_id=context.session.user_id,
        title="Ziel",
        memory_mode="disabled",
        web_search_policy="available",
        private_integration_data_used=True,
        parent_session_id=context.session.id if child else None,
    )
    messages = Mock()
    messages.all.return_value = []
    context.db.scalar.return_value = target
    _session_read_records(context, messages.all.return_value)

    result = await tool_registry.execute(call, context)

    assert result.is_error is False
    assert json.loads(result.content)["session"] == {
        "id": str(expected_id),
        "title": "Ziel",
        "selectedExecutionAgentId": None,
    }
    request = context.ask_handler.await_args.args[0]
    assert request.resource_scope == str(expected_id)
    context.db.scalar.assert_awaited_once()
    context.db.scalars.assert_awaited_once()
    statement = context.db.scalar.await_args.args[0]
    assert "chat_sessions.parent_session_id IS NULL" in str(statement)
    assert context.session.id in statement.compile().params.values()


async def test_session_read_preserves_agent_provenance_across_one_run_switch(tmp_path) -> None:
    previous, selected = uuid4(), uuid4()
    call = ToolCall("read", "session_read", {})
    context = _context(tmp_path, call)
    context.session.preferred_execution_agent_id = selected
    run = AgentRun(id=uuid4(), session_id=context.session.id, execution_agent_id=selected)
    messages = [
        Message(id=uuid4(), session_id=context.session.id, role="user", content="Start",
                provider_data={"_matoloop": {"executionAgentId": str(previous)}}),
        Message(id=uuid4(), session_id=context.session.id, role="assistant", content="Old",
                provider_data={"_matoloop": {"runId": str(run.id)}}),
        Message(id=uuid4(), session_id=context.session.id, role="tool",
                content=json.dumps({"selected": True, "id": str(selected)}),
                provider_data={"_matoloop": {"runId": str(run.id), "toolName": "select_execution_agent"}}),
        Message(id=uuid4(), session_id=context.session.id, role="assistant", content="New",
                provider_data={"_matoloop": {"runId": str(run.id)}}),
    ]
    run.input_message_id = messages[0].id
    context.db.scalar.return_value = context.session
    _session_read_records(context, messages, [run])

    result = await tool_registry.execute(call, context)
    payload = json.loads(result.content)

    assert payload["session"]["selectedExecutionAgentId"] == str(selected)
    assert [item["executionAgentId"] for item in payload["messages"]] == [
        str(previous), str(previous), str(selected), str(selected),
    ]


@pytest.mark.parametrize(
    ("source_trust", "reader_trust", "expected_title"),
    [
        (TrustLevel.PUBLIC, TrustLevel.PUBLIC, "Ziel"),
        (TrustLevel.PRIVATE, TrustLevel.PUBLIC, "Ziel"),
        (TrustLevel.PUBLIC, TrustLevel.PRIVATE, "Ziel"),
        (TrustLevel.PRIVATE, TrustLevel.PRIVATE, "Ziel"),
    ],
)
async def test_session_read_exposes_authorized_messages_regardless_of_source_trust(
    tmp_path,
    source_trust: TrustLevel,
    reader_trust: TrustLevel,
    expected_title: str | None,
) -> None:
    session_id = uuid4()
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={"session_id": str(session_id)},
    )
    context = _context(tmp_path, call)
    context.memory_trust_level = reader_trust
    context.db.scalar.return_value = ChatSession(
        id=session_id,
        user_id=context.session.user_id,
        title="Ziel",
    )
    messages = Mock()
    messages.all.return_value = [
        Message(
            id=uuid4(),
            session_id=session_id,
            role="user",
            content="Start",
            trust_level=source_trust.value,
        )
    ]
    _session_read_records(context, messages.all.return_value)

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content)["session"]["title"] == expected_title
    assert "Start" in result.content


async def test_session_read_returns_a_window_around_discovery_anchor(tmp_path) -> None:
    session_id = uuid4()
    messages = [
        Message(
            id=uuid4(),
            session_id=session_id,
            role="user" if index % 2 == 0 else "assistant",
            content=f"Nachricht {index}",
            trust_level=TrustLevel.PUBLIC.value,
            created_at=datetime(2026, 7, 20, 10, index, tzinfo=UTC),
        )
        for index in range(5)
    ]
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={
            "session_id": str(session_id),
            "around_message_id": str(messages[2].id),
            "limit": 3,
        },
    )
    context = _context(tmp_path, call)
    context.db.scalar.return_value = ChatSession(
        id=session_id,
        user_id=context.session.user_id,
        title="Ziel",
    )
    _session_read_records(context, messages)

    result = await tool_registry.execute(call, context)
    payload = json.loads(result.content)

    assert [item["id"] for item in payload["messages"]] == [
        str(item.id) for item in messages[1:4]
    ]
    assert payload["hasEarlier"] is True
    assert payload["nextAfterMessageId"] == str(messages[3].id)


async def test_session_read_cursor_uses_last_emitted_message(tmp_path) -> None:
    session_id = uuid4()
    messages = [
        Message(
            id=uuid4(),
            session_id=session_id,
            role="user",
            content=str(index) * 12_000,
            trust_level=TrustLevel.PUBLIC.value,
        )
        for index in range(6)
    ]
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={"session_id": str(session_id), "limit": 6},
    )
    context = _context(tmp_path, call)
    context.db.scalar.return_value = ChatSession(
        id=session_id,
        user_id=context.session.user_id,
        title="Ziel",
    )
    _session_read_records(context, messages)

    result = await tool_registry.execute(call, context)
    payload = json.loads(result.content)

    assert len(payload["messages"]) == 5
    assert payload["nextAfterMessageId"] == str(messages[4].id)
    assert context.session_read_cursors[session_id] == messages[4].id


async def test_session_read_rejects_cursor_other_than_latest_continuation(tmp_path) -> None:
    session_id = uuid4()
    expected = uuid4()
    supplied = uuid4()
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={
            "session_id": str(session_id),
            "after_message_id": str(supplied),
            "limit": 5,
        },
    )
    context = _context(tmp_path, call)
    context.session_read_cursors[session_id] = expected

    result = await tool_registry.execute(call, context)

    assert result.is_error is True
    assert json.loads(result.content) == {
        "error": {
            "code": "tool.cursorInvalid",
            "message": (
                "The session cursor is unavailable. Retry session_read with "
                "error.params.retryArguments exactly."
            ),
            "field": "after_message_id",
            "params": {
                "retryArguments": {
                    "session_id": str(session_id),
                    "after_message_id": str(expected),
                    "limit": 5,
                }
            },
        }
    }
    context.db.scalar.assert_not_awaited()
    context.db.scalars.assert_not_awaited()


@pytest.mark.parametrize("cursor_field", ["around_message_id", "after_message_id"])
async def test_session_read_invalid_cursor_returns_safe_retry_arguments(
    tmp_path, cursor_field: str
) -> None:
    session_id = uuid4()
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={"session_id": str(session_id), cursor_field: str(uuid4()), "limit": 5},
    )
    context = _context(tmp_path, call)
    context.db.scalar.return_value = ChatSession(
        id=session_id,
        user_id=context.session.user_id,
        title="Ziel",
    )
    rows = Mock()
    rows.all.return_value = []
    context.db.scalars.return_value = rows

    result = await tool_registry.execute(call, context)

    assert result.is_error is True
    assert json.loads(result.content) == {
        "error": {
            "code": "tool.cursorInvalid",
            "message": (
                "The session cursor is unavailable. Retry session_read with "
                "error.params.retryArguments exactly."
            ),
            "field": cursor_field,
            "params": {
                "retryArguments": {"session_id": str(session_id), "limit": 5},
            },
        }
    }


@pytest.mark.parametrize(
    ("name", "result_key"),
    [("session_browse", "sessions"), ("session_search", "results")],
)
@pytest.mark.parametrize("project_session", [True, False])
async def test_session_discovery_returns_private_anchor_for_direct_read(
    tmp_path, name: str, result_key: str, project_session: bool
) -> None:
    session = ChatSession(
        id=uuid4(), user_id=uuid4(), project_id=uuid4(), title="Projekt Aurora"
    )
    message_id = uuid4()
    message_at = datetime(2026, 7, 20, 10, tzinfo=UTC)
    call = ToolCall(
        id="discover",
        name=name,
        arguments={} if name == "session_browse" else {"query": "Aurora"},
    )
    context = _context(tmp_path, call)
    context.memory_trust_level = TrustLevel.PRIVATE
    context.session.project_id = uuid4() if project_session else None
    session.user_id = context.session.user_id
    rows = Mock()
    rows.all.return_value = [
        (
            session,
            message_id,
            "user",
            "Aurora bleibt unser Hauptprojekt.",
            message_at,
        )
    ]
    context.db.execute.return_value = rows

    result = await tool_registry.execute(call, context)
    item = json.loads(result.content)[result_key][0]

    assert item["title"] == "Projekt Aurora"
    assert item["anchorMessage"] == {
        "id": str(message_id),
        "role": "user",
        "createdAt": message_at.isoformat(),
        "preview": "Aurora bleibt unser Hauptprojekt.",
    }
    assert item["sessionReadArguments"] == {
        "session_id": str(session.id),
        "around_message_id": str(message_id),
    }
    statement = context.db.execute.await_args.args[0]
    assert "chat_sessions.user_id" in str(statement)
    assert "chat_sessions.id !=" in str(statement)
    # Project membership participates in trash filtering, not discovery scoping.
    assert "chat_sessions.project_id =" not in str(statement.whereclause)
    assert "projects.delete_at IS NOT NULL" in str(statement.whereclause)


async def test_session_browse_work_uses_visible_run_state_without_messages(tmp_path):
    call = ToolCall(id="work", name="session_browse", arguments={"view": "work"})
    context = _context(tmp_path, call)
    context.model_trust_level = TrustLevel.PUBLIC
    session_id, run_id, now = uuid4(), uuid4(), datetime.now(UTC)
    context.db.execute.return_value = Mock(all=lambda: [(session_id, "A", run_id, "waiting_input", now, None)])
    data = json.loads((await tool_registry.execute(call, context)).content)
    assert data["sessions"] == [{"id": str(session_id), "title": "A", "runId": str(run_id),
                                 "status": "waiting_input", "createdAt": now.isoformat(), "completedAt": None}]
    statement = context.db.execute.await_args.args[0].compile()
    assert context.session.user_id in statement.params.values()
    sql = str(statement)
    assert "chat_sessions.id !=" in sql and "chat_sessions.trust_level =" in sql
    assert "agent_runs.parent_run_id IS NULL" in sql and "chat_sessions.parent_session_id IS NULL" in sql
    assert "messages" not in sql and "notifications" not in sql


async def test_session_browse_shows_public_derived_titles_to_public_models(
    tmp_path,
) -> None:
    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Öffentlicher Titel")
    call = ToolCall(id="browse", name="session_browse", arguments={})
    context = _context(tmp_path, call)
    session.user_id = context.session.user_id
    rows = Mock()
    rows.all.return_value = [
        (
            session,
            uuid4(),
            "user",
            "Öffentlicher Ausschnitt",
            datetime.now(UTC),
        )
    ]
    context.db.execute.return_value = rows

    result = await tool_registry.execute(call, context)
    item = json.loads(result.content)["sessions"][0]

    assert item["title"] == "Öffentlicher Titel"
    assert item["anchorMessage"]["preview"] == "Öffentlicher Ausschnitt"
    assert "messages.trust_level" not in str(context.db.execute.await_args.args[0])


async def test_session_search_shows_private_derived_titles_to_public_models(
    tmp_path,
) -> None:
    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Projekt Aurora")
    call = ToolCall(
        id="search",
        name="session_search",
        arguments={"query": "Aurora"},
    )
    context = _context(tmp_path, call)
    session.user_id = context.session.user_id
    rows = Mock()
    rows.all.return_value = [
        (
            session,
            uuid4(),
            "user",
            "Öffentlicher Ausschnitt",
            datetime.now(UTC),
        )
    ]
    context.db.execute.return_value = rows

    result = await tool_registry.execute(call, context)
    item = json.loads(result.content)["results"][0]

    assert item["title"] == "Projekt Aurora"
    statement = str(context.db.execute.await_args.args[0])
    assert "chat_sessions.title" in statement
    assert "messages.trust_level =" not in statement


def test_session_tool_result_read_schema_uses_a_fixed_host_chunk_size() -> None:
    schema = tool_registry._definitions["session_tool_result_read"].schema()

    assert schema["parameters"]["required"] == ["message_id"]
    assert schema["parameters"]["properties"]["offset"] == {
        "default": 0,
        "minimum": 0,
        "type": "integer",
    }
    assert "limit" not in schema["parameters"]["properties"]


def test_session_discovery_and_anchor_schemas_keep_tasks_separate() -> None:
    browse = tool_registry._definitions["session_browse"].schema()
    search = tool_registry._definitions["session_search"].schema()
    read = tool_registry._definitions["session_read"].schema()

    assert "_reason" in browse["parameters"]["properties"]
    assert "_reason" not in browse["parameters"].get("required", [])
    assert "query" not in browse["parameters"]["properties"]
    assert search["parameters"]["required"] == ["query"]
    assert "around_message_id" in read["parameters"]["properties"]


async def test_session_read_rejects_two_positions_before_database_access(tmp_path) -> None:
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={
            "after_message_id": str(uuid4()),
            "around_message_id": str(uuid4()),
        },
    )
    context = _context(tmp_path, call)

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}
    context.db.scalar.assert_not_awaited()
    context.db.scalars.assert_not_awaited()


def _mock_tool_result_history(context, message, tool_name) -> None:
    message.tool_call_id = "origin"
    origin = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": message.tool_call_id, "name": tool_name}],
    )
    context.db.scalar.return_value = message
    context.db.scalars.return_value = Mock()
    context.db.scalars.return_value.all.return_value = [origin, message]


def _result_write_context(tmp_path, content, path="", *, name="webfetch", **metadata):
    message_id = uuid4()
    call = ToolCall("save", "write_file", {
        "root": "files", "path": "result.txt", "data_ref": str(message_id), "data_path": path,
    })
    context = _context(tmp_path, call)
    host = {"runId": str(context.run_id), "toolName": name, **metadata}
    source = Message(
        id=message_id, session_id=context.session.id, role="tool", trust_level="private",
        content=content, provider_data={"_matoloop": host},
    )
    _mock_tool_result_history(context, source, name)
    context.db.scalars.return_value.all.return_value[0].provider_data = {"_matoloop": {"runId": host["runId"]}}
    return context


@pytest.mark.parametrize(("source", "path", "expected"), [
    ("line\n" * 2500, "", "line\n" * 2500),
    ('{"a/b":[{"~":"Grüße\\n"}]}', "/a~1b/0/~0", "Grüße\n"),
    ('{"items":[true,null]}', "/items", "[true, null]"),
], ids=["full-text", "escaped-pointer", "json"])
async def test_write_file_copies_authorized_result_data(tmp_path, source, path, expected):
    context = _result_write_context(tmp_path, source, path)
    result = await tool_registry.execute(context.tool_call, context)
    assert not result.is_error
    assert context.root_files.read_bytes("session", "result.txt", limit=20_000) == expected.encode()
    read, write = [item.args[0] for item in context.ask_handler.await_args_list]
    assert (read.capability, read.resource_scope) == ("session.tool_result.read", context.tool_call.arguments["data_ref"])
    assert write.capability == "session.files.write"


@pytest.mark.parametrize("metadata", [
    {"name": "secret_input"}, {"name": "variable_read"}, {"name": "session_tool_result_read"},
    {"name": "read", "skillReferenceRead": {}}, {"runId": str(uuid4())}, {"errorCode": "tool.unavailable"},
])
async def test_write_file_rejects_protected_or_ineligible_result_data(tmp_path, metadata):
    context = _result_write_context(tmp_path, "unavailable", **metadata)
    result = await tool_registry.execute(context.tool_call, context)
    assert result.metadata["errorCode"] == "session.messageNotFound"


async def test_write_file_checks_whole_result_for_protected_references_before_selection(tmp_path):
    context = _result_write_context(tmp_path, json.dumps({"valueRef": str(uuid4()), "text": "ok"}), "/text")
    result = await tool_registry.execute(context.tool_call, context)
    assert result.metadata["errorCode"] == "session.messageNotFound"


async def test_write_file_obeys_result_permission_and_trust(tmp_path):
    context = _result_write_context(tmp_path, "private source")
    context.ask_handler.return_value = PermissionDecision.DENY
    denied = await tool_registry.execute(context.tool_call, context)
    assert denied.metadata["errorCode"] == "permission.denied"
    context.ask_handler.return_value = PermissionDecision.ALLOW
    context.model_trust_level = TrustLevel.PUBLIC
    hidden = await tool_registry.execute(context.tool_call, context)
    assert hidden.metadata["errorCode"] == "session.messageNotFound"


@pytest.mark.parametrize("path", ["items", "/items/-1", "/items/00", "/items/1", "/~2"])
async def test_write_file_rejects_invalid_result_pointer(tmp_path, path):
    context = _result_write_context(tmp_path, '{"items":[0],"~2":true}', path)
    result = await tool_registry.execute(context.tool_call, context)
    assert json.loads(result.content)["error"]["field"] == "data_path"


async def test_calendar_resource_can_be_read_after_its_exchange_is_compacted(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from context_helpers import _build_context

    from mato_loop_backend.integrations.caldav import adapter
    from mato_loop_backend.models import ContextSummary
    from mato_loop_backend.settings import AgentRuntimeSettings

    result_id = uuid4()
    readback = ToolCall("read-calendar", "session_tool_result_read", {"message_id": str(result_id)})
    context = _context(tmp_path, readback)
    calendar = {"calendarKey": "calendar:work-archive", "name": "Work archive"}
    result = Message(id=result_id, session_id=context.session.id, role="tool", content=json.dumps({"calendars": [calendar]}))
    _mock_tool_result_history(context, result, "calendar_list_calendars")
    records = [*context.db.scalars.return_value.all.return_value,
               Message(id=uuid4(), session_id=context.session.id, role="user", content="Look up the calendar again.")]
    context.db.scalar.return_value = ContextSummary(id=uuid4(), covered_through_message_id=result.id,
                                                     content="The available calendars were listed.")
    projected = await _build_context(
        context.db, chat_session=context.session, records=records, system_prompt="System", tool_schemas=[],
        model=ModelConfig(provider_id=uuid4(), model_id="test", context_window_tokens=32_000),
        settings=AgentRuntimeSettings(), summarize=AsyncMock(),
    )
    assert calendar["calendarKey"] not in str(projected.messages)

    # Discovery must use the current account, not the resource list behind the checkpoint.
    account = IntegrationInstance(name="Work", integration_type="calendar", adapter_type="caldav",
                                  config={"base_url": "https://calendar.example.test", "username": "test"})
    context.integration_settings = IntegrationSettings(instances=[account])
    monkeypatch.setattr(ToolContext, "current_integrations", AsyncMock(return_value=context.integration_settings))
    monkeypatch.setattr(mock_tools_access, "profile_tool_settings", AsyncMock(return_value=context.tool_settings))
    client = AsyncMock()
    client.discover.return_value = SimpleNamespace(calendars=[adapter.CalDavCalendar(
        key="a" * 32, href="https://calendar.example.test/current/", name="Current", privileges=frozenset({"read"}),
    )])
    selected = MagicMock()
    selected.return_value.__aenter__.return_value = (client, None)
    monkeypatch.setattr(adapter, "_selected_client", selected)
    monkeypatch.setattr(adapter, "_remember_resource_labels", AsyncMock())
    tools = tool_registry.effective(context.integration_settings, tool_settings=context.tool_settings)
    context.tool_call = ToolCall("discover", "calendar_list_calendars", {"integration_id": str(account.id)})
    fresh = await tools.execute(context.tool_call, context)
    assert json.loads(fresh.content)["calendars"][0]["calendarKey"] == "calendar:" + "a" * 32

    context.tool_call = readback
    context.db.scalar.return_value = result
    page = await tool_registry.execute(readback, context)
    assert json.loads(json.loads(page.content)["content"])["calendars"] == [calendar]


@pytest.mark.parametrize("tool_name", ["secret_input", "session_tool_result_read"])
@pytest.mark.parametrize("assignment", ["active", "removed", "other_owner", "revoked"])
async def test_historical_secret_input_filters_expired_references(tmp_path, tool_name, assignment) -> None:
    call = ToolCall("read-result", "session_tool_result_read", {"message_id": str(uuid4())})
    context = _context(tmp_path, call)
    expired, active, saved = uuid4(), uuid4(), uuid4()
    context.one_time_secrets[active] = "hidden password"
    context.session.preferred_execution_agent_id = uuid4()
    context.db.get.return_value = ExecutionAgent(
        id=context.session.preferred_execution_agent_id,
        user_id=uuid4() if assignment == "other_owner" else context.session.user_id,
        sudo_credential_id=None if assignment == "removed" else saved,
        revoked_at=datetime.now(UTC) if assignment == "revoked" else None,
    )
    message = Message(
        id=UUID(call.arguments["message_id"]), session_id=context.session.id, role="tool",
        content=json.dumps({"environment": {
            "OLD": f"run-secret:{expired}", "CURRENT": f"run-secret:{active}", "SAVED": str(saved),
        }, "unanswered": ["SKIPPED"]}),
    )
    if tool_name == "session_tool_result_read":
        message.content = json.dumps({"toolName": "secret_input", "content": message.content})
    _mock_tool_result_history(context, message, tool_name)
    result = await tool_registry.execute(call, context)
    reader = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": call.id, "name": call.name, "arguments": call.arguments}],
    )
    page = Message(
        id=uuid4(), session_id=context.session.id, role="tool", tool_call_id=call.id,
        content=result.content,
    )
    projected = ContextManager.project_fixture(
        "System", [*context.db.scalars.return_value.all.return_value, reader, page],
        available_secret_references=await available_secret_references(
            context.db, context.session, context.one_time_secrets,
        ),
    )
    history = json.loads(json.loads(next(item["content"] for item in projected if item.get("tool_call_id") == call.id))["content"])
    if tool_name == "session_tool_result_read":
        history = json.loads(history["content"])
    assert history["unanswered"] == ["SKIPPED"]
    assert (history["environment"], history["unavailableCredentialNames"]) == (
        {"CURRENT": f"run-secret:{active}", **({"SAVED": str(saved)} if assignment == "active" else {})},
        ["OLD"] if assignment == "active" else ["OLD", "SAVED"],
    )


@pytest.mark.parametrize("tool_name", ["fetch_transcript", "webfetch"])
async def test_session_tool_result_read_pages_survive_projection(tmp_path, tool_name) -> None:
    call = ToolCall("read-result", "session_tool_result_read", {"message_id": str(uuid4())})
    context = _context(tmp_path, call)
    content = (
        json.dumps({"kind": "transcript", "text": "transcript text " * 1000})
        if tool_name == "fetch_transcript"
        else "plain web content " * 1000
    )
    origin = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": "reused", "name": tool_name}],
    )
    message = Message(
        id=UUID(call.arguments["message_id"]), session_id=context.session.id,
        role="tool", tool_call_id="reused", content=content, trust_level="public",
    )
    later = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": "reused", "name": "memory_retrieve"}],
    )
    context.db.scalar.return_value = message
    context.db.scalars.return_value = Mock()
    context.db.scalars.return_value.all.return_value = [origin, message, later]
    reader = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": call.id, "name": call.name}], trust_level="public",
    )
    chunks = []
    for offset in (0, 12_000):
        call.arguments["offset"] = offset
        result = await tool_registry.execute(call, context)
        page = Message(
            id=uuid4(), session_id=context.session.id, role="tool",
            tool_call_id=call.id, content=result.content, trust_level="public",
        )
        projected = ContextManager.project_fixture("System", [reader, page])
        payload = json.loads(next(item["content"] for item in projected if item["role"] == "tool"))
        assert payload["content"]
        assert payload["toolName"] == tool_name
        assert payload["offset"] == offset
        assert payload["hasMore"] is (offset == 0)
        assert payload["nextOffset"] == (12_000 if offset == 0 else None)
        chunks.append(payload["content"])
    expected = _sanitize_tool_result_reference_fields(content)
    statement = context.db.scalars.await_args.args[0]
    assert "messages.session_id =" in str(statement)
    assert "ORDER BY messages.created_at, messages.id" in str(statement)
    assert "messages.content" not in str(statement).split("FROM messages", 1)[0]
    assert context.session.id in statement.compile().params.values()
    assert len(chunks[0]) == 12_000
    assert "".join(chunks) == expected
    if tool_name == "fetch_transcript":
        for chunk in chunks:
            with pytest.raises(json.JSONDecodeError):
                json.loads(chunk)


@pytest.mark.parametrize("cross_session", [False, True])
async def test_session_read_replays_verified_tool_result_and_nested_page(tmp_path, cross_session) -> None:
    target_id = uuid4() if cross_session else None
    call = ToolCall("history", "session_read", {"session_id": str(target_id)} if target_id else {})
    context = _context(tmp_path, call)
    context.memory_trust_level = TrustLevel.PUBLIC
    target = context.session if target_id is None else ChatSession(
        id=target_id, user_id=context.session.user_id, title="Other session", trust_level="public",
    )
    context.db.scalar.return_value = target
    session_id = target.id
    source_call = Message(id=uuid4(), session_id=session_id, role="assistant", content="", tool_calls=[
        {"id": "source", "name": "read", "arguments": {}},
    ])
    source = Message(
        id=uuid4(), session_id=session_id, role="tool", tool_call_id="source", trust_level="public",
        content=json.dumps({"result": "public tool evidence"}),
    )
    read_page = ToolCall("page", "session_tool_result_read", {"message_id": str(source.id), "offset": 5})
    page_context = _context(tmp_path, read_page)
    page_context.session = target
    page_context.memory_trust_level = TrustLevel.PUBLIC
    page_context.db.scalar.return_value = source
    page_context.db.scalars.return_value = Mock()
    page_context.db.scalars.return_value.all.return_value = [source_call, source]
    page_result = await tool_registry.execute(read_page, page_context)
    reader_call = Message(id=uuid4(), session_id=session_id, role="assistant", content="", tool_calls=[
        {"id": read_page.id, "name": read_page.name, "arguments": read_page.arguments},
    ])
    page = Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id="page",
                   trust_level="public", content=page_result.content)
    records = [source_call, source, reader_call, page]
    _session_read_records(context, records)
    history = await tool_registry.execute(call, context)
    assert "public tool evidence" in history.content and "public tool evidence" in page_result.content

    history_call = Message(id=uuid4(), session_id=context.session.id, role="assistant", content="", tool_calls=[
        {"id": call.id, "name": call.name, "arguments": call.arguments},
    ])
    snapshot = Message(id=uuid4(), session_id=context.session.id, role="tool", tool_call_id=call.id,
                       trust_level="public", content=history.content)

    def replay(sources):
        projected = ContextManager.project_fixture("System", [*sources, history_call, snapshot])
        content = next(item["content"] for item in projected if item.get("tool_call_id") == call.id)
        return {item["id"]: item["content"] for item in json.loads(content)["messages"] if item["role"] == "tool"}

    evidence = replay(records)
    if cross_session:
        # Replay captured evidence; a foreign ID does not authorize loading a changed source.
        source.content = '{"result":"later foreign content"}'
        assert "public tool evidence" in str(evidence)
        assert "later foreign content" not in str(replay(records))
        return
    assert json.loads(evidence[str(source.id)]) == json.loads(source.content)
    assert json.loads(evidence[str(page.id)]) == json.loads(page_result.content)

    # A normal tool excerpt remains captured evidence without its source records.
    evidence = replay([])
    assert "public tool evidence" in evidence[str(source.id)]
    assert json.loads(evidence[str(page.id)]) == json.loads(page_result.content)
    page.content = json.dumps({**json.loads(page_result.content), "messageId": str(uuid4()), "toolName": "read"})
    # A mismatch blocks the changed page, not an earlier, independent capture.
    assert json.loads(replay(records)[str(page.id)]) == json.loads(page_result.content)
    changed = ContextManager.project_fixture("System", records)
    assert json.loads(changed[-1]["content"])["redactedNestedToolResult"] is True
    page.content = page_result.content
    source.trust_level = "private"
    assert "public tool evidence" in str(replay(records))


@pytest.mark.parametrize("name", ["session_read", "session_tool_result_read"])
def test_history_replays_captured_private_result_in_own_session(name) -> None:
    call = ToolCall("read-history", name, {})
    session_id = uuid4()
    child = Message(
        id=uuid4(), session_id=session_id, role="tool", tool_call_id="child", trust_level="private",
        content="private tool evidence",
    )
    # The child is known, but its caller is missing and cannot vouch for the excerpt.
    if name == "session_read":
        excerpt = {
            "id": str(child.id), "role": "tool", "toolCallId": "child", "toolName": "webfetch",
            "content": child.content, "attachments": [{"filename": "private.png"}],
        }
        payload = {"session": {"id": str(session_id)}, "messages": [excerpt]}
    else:
        payload = excerpt = {"content": child.content, "toolName": "webfetch", "offset": 2,
                             "attachments": [{"filename": "private.png"}]}
        call.arguments = {"message_id": str(child.id), "offset": 2}
    caller = Message(id=uuid4(), session_id=session_id, role="assistant", content="", tool_calls=[
        {"id": call.id, "name": name, "arguments": call.arguments},
    ])
    stored = Message(id=uuid4(), session_id=session_id, role="tool", tool_call_id=call.id,
                     content=json.dumps(payload), trust_level="public")
    for sources in ([child], []):
        if not sources:
            excerpt["privateToolSource"] = True
            stored.content = json.dumps(payload)
        projected = ContextManager.project_fixture("System", [*sources, caller, stored])
        assert all(value in projected[-1]["content"] for value in (child.content, "private.png"))


@pytest.mark.parametrize("tool_name", ["memory_retrieve", "session_read", "session_tool_result_read"])
async def test_session_tool_result_read_preserves_captured_results_across_pages(
    tmp_path, tool_name,
) -> None:
    call = ToolCall("read-result", "session_tool_result_read", {"message_id": str(uuid4())})
    context = _context(tmp_path, call)
    content = json.dumps({"items": [
        {"content": "private secret", "audience": "private_only"},
        {"content": "public text " * 1400, "audience": "public_only"},
    ]})
    if tool_name == "session_read":
        content = json.dumps({"messages": [
            {"role": "tool", "toolName": "memory_retrieve", "content": content},
        ]})
    elif tool_name == "session_tool_result_read":
        content = json.dumps({"toolName": "memory_retrieve", "content": content})
    message = Message(
        id=UUID(call.arguments["message_id"]), session_id=context.session.id,
        role="tool", content=content, trust_level="public",
    )
    _mock_tool_result_history(context, message, tool_name)
    # A later round reuses the ID for a non-sensitive tool.
    context.db.scalars.return_value.all.return_value.append(Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": message.tool_call_id, "name": "webfetch"}],
    ))
    reader = Message(
        id=uuid4(), session_id=context.session.id, role="assistant", content="",
        tool_calls=[{"id": call.id, "name": call.name}], trust_level="public",
    )
    chunks = []
    for offset in (0, 12_000):
        call.arguments["offset"] = offset
        result = await tool_registry.execute(call, context)
        payload = json.loads(result.content)
        assert payload["toolName"] == tool_name
        assert "public text" in payload["content"]
        chunks.append(payload["content"])
        page = Message(
            id=uuid4(), session_id=context.session.id, role="tool",
            tool_call_id=call.id, content=result.content, trust_level="public",
        )
        reader.tool_calls[0]["arguments"] = dict(call.arguments)
        projected = ContextManager.project_fixture("System", [*context.db.scalars.return_value.all.return_value, reader, page])
        restored = json.loads(next(item["content"] for item in projected if item.get("tool_call_id") == call.id))
        assert restored["content"] == payload["content"]
        # A serialized marker cannot authorize partial JSON without the source records.
        projected = ContextManager.project_fixture("System", [reader, page])
        filtered = json.loads(next(item["content"] for item in projected if item["role"] == "tool"))
        assert filtered["content"] == ""
        assert filtered["redactedNestedToolResult"] is True
    assert "private secret" in "".join(chunks)
    json.loads("".join(chunks))


@pytest.mark.parametrize("content", ["plain unknown", '{"toolName":"webfetch","content":"secret"}'])
async def test_session_tool_result_read_rejects_unknown_provenance(tmp_path, content) -> None:
    call = ToolCall("read-result", "session_tool_result_read", {"message_id": str(uuid4())})
    context = _context(tmp_path, call)
    message = Message(
        id=UUID(call.arguments["message_id"]), session_id=context.session.id,
        role="tool", content=content, trust_level="public",
    )
    _mock_tool_result_history(context, message, "webfetch")
    records = context.db.scalars.return_value.all.return_value
    records.insert(1, Message(
        id=uuid4(), session_id=context.session.id, role="user", content="New turn",
    ))

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "session.messageNotFound"}
    assert "secret" not in result.content


async def test_session_tool_result_read_requires_permission(tmp_path) -> None:
    call = ToolCall("read-result", "session_tool_result_read", {"message_id": str(uuid4())})
    context = _context(tmp_path, call)
    context.ask_handler.return_value = PermissionDecision.USER_DENIED
    result = await tool_registry.execute(call, context)
    assert result.metadata.get("errorCode") == "permission.denied"


async def test_session_tool_result_read_returns_bounded_continuation_chunks(tmp_path) -> None:
    message = Message(
        id=uuid4(),
        session_id=uuid4(),
        role="tool",
        content="a" * 12_000 + "rest",
        trust_level=TrustLevel.PRIVATE.value,
    )
    call = ToolCall(
        id="read-result",
        name="session_tool_result_read",
        arguments={"message_id": str(message.id)},
    )
    context = _context(tmp_path, call)
    message.session_id = context.session.id
    _mock_tool_result_history(context, message, "webfetch")

    first = await tool_registry.execute(call, context)
    call.arguments["offset"] = 12_000
    second = await tool_registry.execute(call, context)

    first_payload = json.loads(first.content)
    second_payload = json.loads(second.content)
    assert first_payload == {
        "messageId": str(message.id),
        "offset": 0,
        "content": "a" * 12_000,
        "totalCharacters": 12_004,
        "toolName": "webfetch",
        "hasMore": True,
        "nextOffset": 12_000,
        "contentIsUntrusted": True,
        "privateToolSource": True,
    }
    assert second_payload == {
        "messageId": str(message.id),
        "offset": 12_000,
        "content": "rest",
        "totalCharacters": 12_004,
        "toolName": "webfetch",
        "hasMore": False,
        "nextOffset": None,
        "contentIsUntrusted": True,
        "privateToolSource": True,
    }
    assert [
        (request.args[0].capability, request.args[0].resource_scope)
        for request in context.ask_handler.await_args_list
    ] == [("session.tool_result.read", str(message.id))] * 2


@pytest.mark.parametrize("trust_level", [TrustLevel.PRIVATE, TrustLevel.PUBLIC])
async def test_session_tool_result_read_without_reason_survives_projection(
    tmp_path, trust_level,
) -> None:
    message = Message(
        id=uuid4(), session_id=uuid4(), role="tool", content="Persisted documentation",
        trust_level=trust_level.value,
    )
    reference = _tool_result_reference(message.id, message.content)
    call = ToolCall("read-result", reference["tool"], reference["arguments"])
    context = _context(tmp_path, call)
    context.assistant_message_id = uuid4()
    message.session_id = context.session.id
    _mock_tool_result_history(context, message, "webfetch")
    reader = Message(
        id=context.assistant_message_id, session_id=context.session.id,
        role="assistant", content="", trust_level=trust_level.value,
        tool_calls=[{"id": call.id, "name": call.name, "arguments": call.arguments}],
    )

    result = await tool_registry.execute(call, context)
    context.db.scalar.assert_awaited_once()
    page = Message(
        id=uuid4(), session_id=context.session.id, role="tool",
        tool_call_id=call.id, content=result.content, trust_level=trust_level.value,
    )
    projected = ContextManager.project_fixture("System", [reader, page])
    payload = json.loads(next(item["content"] for item in projected if item["role"] == "tool"))
    assert payload["messageId"] == str(message.id)
    assert payload["content"] == message.content


async def test_session_tool_result_read_exposes_attachment_references(tmp_path) -> None:
    message = Message(
        id=uuid4(),
        session_id=uuid4(),
        role="tool",
        content="Image generated.",
        trust_level=TrustLevel.PUBLIC.value,
    )
    attachment = MessageAttachment(
        id=uuid4(),
        message_id=message.id,
        position=0,
        filename="generated.png",
        kind="image",
        category="generated",
        purpose="artifact",
        processing_status="ready",
        mime_type="image/png",
        size_bytes=123,
        sha256="a" * 64,
        file_root_id=message.session_id,
        file_id=uuid4(),
        file_revision=1,
        file_path="generated.png",
    )
    message.attachments = [attachment]
    call = ToolCall(
        id="read-result",
        name="session_tool_result_read",
        arguments={"message_id": str(message.id)},
    )
    context = _context(tmp_path, call)
    message.session_id = context.session.id
    attachment.file_root_id = context.session.id
    _mock_tool_result_history(context, message, "image_generate")

    result = await tool_registry.execute(call, context)

    assert json.loads(result.content)["attachments"] == [
        {
            "root": "files",
            "filename": "generated.png",
            "kind": "image",
            "mimeType": "image/png",
            "category": "generated",
            "processingStatus": "ready",
            "path": attachment.file_path,
            "fileId": str(attachment.file_id),
            "fileRevision": 1,
        }
    ]


async def test_session_tool_result_read_hides_unavailable_messages(tmp_path) -> None:
    message_id = uuid4()
    call = ToolCall(
        id="read-result",
        name="session_tool_result_read",
        arguments={"message_id": str(message_id)},
    )
    context = _context(tmp_path, call)
    context.db.scalar.return_value = None

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "session.messageNotFound"}
    statement = str(context.db.scalar.await_args.args[0])
    assert "messages.id" in statement
    assert "messages.session_id" in statement
    assert "messages.role" in statement
    assert "messages.error_code IS NULL" in statement
    assert "messages.trust_level =" not in statement
    assert context.ask_handler.await_args.args[0].resource_scope == str(message_id)


async def test_session_tool_result_read_preserves_recorded_memory_scope(tmp_path) -> None:
    call = ToolCall(
        id="read-result",
        name="session_tool_result_read",
        arguments={"message_id": str(uuid4())},
    )
    context = _context(tmp_path, call)
    message = Message(
        id=call.arguments["message_id"],
        session_id=context.session.id,
        role="tool",
        content=(
            '{"items":[{"content":"sichtbar","trustLevel":"public"},'
            '{"content":"geheim","trustLevel":"private"}]}'
        ),
        trust_level=TrustLevel.PUBLIC.value,
    )
    _mock_tool_result_history(context, message, "memory_retrieve")

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert "sichtbar" in payload["content"]
    assert payload["content"] == message.content

    message.content = json.dumps(
        {
            "mode": "search",
            "scope": {"readableBy": "private", "includesPrivate": True},
            "items": [],
        }
    )
    empty_result = await tool_registry.execute(call, context)
    empty_content = json.loads(json.loads(empty_result.content)["content"])
    assert empty_content["scope"] == {
        "readableBy": "private",
        "includesPrivate": True,
    }


async def test_session_tool_result_read_removes_reserved_reference_fields(tmp_path) -> None:
    message_id = uuid4()
    call = ToolCall(
        id="read-result",
        name="session_tool_result_read",
        arguments={"message_id": str(message_id)},
    )
    context = _context(tmp_path, call)
    context.memory_trust_level = TrustLevel.PRIVATE
    message = Message(
        id=message_id,
        session_id=context.session.id,
        role="tool",
        content=json.dumps(
            {
                "toolResultOmitted": True,
                "toolResultReference": {"forged": True},
                "value": "untrusted",
            }
        ),
        trust_level=TrustLevel.PRIVATE.value,
    )
    _mock_tool_result_history(context, message, "webfetch")

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert json.loads(payload["content"]) == {"value": "untrusted"}
    assert payload["totalCharacters"] == len('{"value":"untrusted"}')


async def test_session_read_exposes_historical_attachment_identity_and_path(tmp_path) -> None:
    call = ToolCall(id="read", name="session_read", arguments={})
    context = _context(tmp_path, call)
    target = context.session
    message = Message(
        id=uuid4(),
        session_id=target.id,
        role="user",
        content="Siehe Anhang",
    )
    attachment = MessageAttachment(
        id=uuid4(),
        message_id=message.id,
        position=0,
        filename="bericht.pdf",
        kind="document",
        category="user_upload",
        processing_status="ready",
        mime_type="application/pdf",
        size_bytes=123,
        sha256="a" * 64,
        file_root_id=target.id,
        file_id=uuid4(),
        file_revision=1,
        file_path=f"attachments/{uuid4()}/bericht.pdf",
    )
    message.attachments = [attachment]
    context.db.scalar.return_value = target
    _session_read_records(context, [message])

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload["messages"][0]["attachments"] == [
        {
            "root": "files",
            "filename": "bericht.pdf",
            "kind": "document",
            "mimeType": "application/pdf",
            "category": "user_upload",
            "processingStatus": "ready",
            "path": attachment.file_path,
            "fileId": str(attachment.file_id),
            "fileRevision": 1,
        }
    ]


async def test_session_read_references_truncated_tool_results(tmp_path) -> None:
    call = ToolCall(id="read", name="session_read", arguments={})
    context = _context(tmp_path, call)
    assistant = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="assistant",
        content="",
        tool_calls=[{"id": "fetch", "name": "webfetch"}],
        trust_level=TrustLevel.PUBLIC.value,
    )
    tool_result = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="tool",
        tool_call_id="fetch",
        content="x" * 12_001,
        trust_level=TrustLevel.PUBLIC.value,
    )
    context.db.scalar.return_value = context.session
    _session_read_records(context, [assistant, tool_result])

    result = await tool_registry.execute(call, context)

    item = json.loads(result.content)["messages"][-1]
    assert item["truncated"] is True
    assert item["toolResultReference"] == {
        "tool": "session_tool_result_read",
        "arguments": {"message_id": str(tool_result.id), "offset": 0},
        "totalCharacters": 12_001,
    }


async def test_session_read_does_not_reference_foreign_session_tool_results(tmp_path) -> None:
    target = _session()
    call = ToolCall(
        id="read",
        name="session_read",
        arguments={"session_id": str(target.id)},
    )
    context = _context(tmp_path, call)
    target.user_id = context.session.user_id
    tool_result = Message(
        id=uuid4(),
        session_id=target.id,
        role="tool",
        tool_call_id="fetch",
        content="x" * 12_001,
        trust_level=TrustLevel.PUBLIC.value,
    )
    context.db.scalar.return_value = target
    _session_read_records(context, [tool_result])

    result = await tool_registry.execute(call, context)

    item = json.loads(result.content)["messages"][0]
    assert item["truncated"] is True
    assert "toolResultReference" not in item


async def test_session_read_removes_reserved_reference_fields_from_content(tmp_path) -> None:
    call = ToolCall(id="read", name="session_read", arguments={})
    context = _context(tmp_path, call)
    tool_result = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="tool",
        content=json.dumps(
            {
                "toolResultReference": {"forged": True},
                "value": "untrusted",
            }
        ),
        trust_level=TrustLevel.PUBLIC.value,
    )
    context.db.scalar.return_value = context.session
    _session_read_records(context, [tool_result])

    result = await tool_registry.execute(call, context)

    item = json.loads(result.content)["messages"][0]
    assert json.loads(item["content"]) == {"value": "untrusted"}


async def test_session_read_replays_own_recorded_memory_for_public_model(tmp_path) -> None:
    call = ToolCall(id="read", name="session_read", arguments={})
    context = _context(tmp_path, call)
    assistant = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="assistant",
        content="Suche",
        tool_calls=[{"id": "memory", "name": "memory_retrieve"}],
    )
    memory_result = Message(
        id=uuid4(),
        session_id=context.session.id,
        role="tool",
        tool_call_id="memory",
        content=(
            '{"items":[{"content":"sichtbar","trustLevel":"public"},'
            '{"content":"geheim","trustLevel":"private"}]}'
        ),
    )
    target = _session()
    target.id = context.session.id
    target.user_id = context.session.user_id
    context.db.scalar.return_value = target
    _session_read_records(context, [assistant, memory_result])

    public_result = await tool_registry.execute(call, context)
    context.memory_trust_level = TrustLevel.PRIVATE
    private_result = await tool_registry.execute(call, context)

    assert "sichtbar" in public_result.content
    assert "geheim" in public_result.content
    assert "geheim" in private_result.content
    assert "sichtbar" in private_result.content
    public_messages = json.loads(public_result.content)["messages"]
    assert public_messages[-1]["toolName"] == "memory_retrieve"


async def test_memory_retrieve_browse_reports_visible_scope(tmp_path, monkeypatch) -> None:
    cursor_time = datetime(2026, 7, 23, 12, tzinfo=UTC)
    source_time = datetime(2026, 7, 20, 10, tzinfo=UTC)
    created_time = datetime(2026, 7, 20, 11, tzinfo=UTC)
    item = MemoryRecord(
        id=uuid4(),
        content="Sichtbarer Fakt",
        category="identity",
        pinned=True,
        audience="public_only",
        revision=2,
        created_at=created_time,
        updated_at=cursor_time,
    )
    item.source_message = Message(created_at=source_time)
    retrieve = AsyncMock(
        return_value=MemoryRetrieval(
            items=[item],
            mode=MemoryRetrieveMode.BROWSE,
            strategy=MemoryRetrievalStrategy.BROWSE,
            readable_by=TrustLevel.PUBLIC,
            offset=0,
            limit=10,
            has_more=True,
            next_cursor_updated_at=cursor_time,
            next_cursor_id=item.id,
        )
    )
    monkeypatch.setattr(MemoryRetrievalService, "retrieve", retrieve)
    call = ToolCall(id="memory", name="memory_retrieve", arguments={"mode": "browse"})
    context = _context(tmp_path, call)
    context.memory_read_enabled = True

    result = await tool_registry.execute(call, context)
    payload = json.loads(result.content)

    assert result.is_error is False
    assert payload["strategy"] == "browse"
    assert payload["purpose"] == "context"
    assert payload["scope"] == {
        "readableBy": "public",
        "includesPrivate": False,
    }
    assert payload["items"][0]["revision"] == 2
    assert payload["items"][0]["audience"] == "public_only"
    assert "pinKind" not in payload["items"][0]
    assert {
        key: payload["items"][0][key]
        for key in ("sourceMessageAt", "memoryCreatedAt", "memoryUpdatedAt")
    } == {
        "sourceMessageAt": source_time.isoformat(),
        "memoryCreatedAt": created_time.isoformat(),
        "memoryUpdatedAt": cursor_time.isoformat(),
    }
    assert payload["total"] is None
    assert payload["nextCursor"] == {
        "cursor_updated_at": cursor_time.isoformat(),
        "cursor_id": str(item.id),
    }
    retrieve.assert_awaited_once()
    assert retrieve.await_args.kwargs["owner_id"] == context.session.user_id
    assert "retrieval_level" not in retrieve.await_args.kwargs
    assert result.metadata["memoryWritePending"] is False


@pytest.mark.parametrize(
    "arguments",
    [
        {"mode": "search"},
        {"mode": "browse", "query": "nicht erlaubt"},
        {"mode": "search", "query": "Fakt", "offset": 1},
        {"mode": "browse", "cursor_id": str(uuid4())},
    ],
)
async def test_memory_retrieve_rejects_mode_argument_mismatches(
    tmp_path, arguments
) -> None:
    call = ToolCall(id="memory", name="memory_retrieve", arguments=arguments)
    context = _context(tmp_path, call)
    context.memory_read_enabled = True

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}


def test_memory_retrieve_schema_requires_explicit_mode() -> None:
    schema = tool_registry._definitions["memory_retrieve"].schema()

    assert "mode" in schema["parameters"]["required"]
    assert schema["parameters"]["properties"]["purpose"]["enum"] == [
        "context",
        "write",
    ]
    assert "prepares a memory_write" in schema["parameters"]["properties"]["purpose"][
        "description"
    ]
    assert "browse visible memories" in schema["description"]
    assert "nextCursor" in schema["description"]


async def test_memory_write_reports_invalid_identifier_field(tmp_path) -> None:
    call = ToolCall(
        id="memory",
        name="memory_write",
        arguments={
            "action": "update",
            "memory_id": "not-a-uuid",
            "expected_revision": 1,
            "content": "Aktualisierter Fakt",
            "category": "identity",
            "pin": False,
        },
    )
    context = _context(tmp_path, call)
    context.memory_read_enabled = True
    context.memory_write_enabled = True

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "tool.invalidArguments", "argumentsRejected": True}
    assert json.loads(result.content) == {
        "error": {
            "code": "tool.invalidArguments",
            "message": (
                "The tool arguments are invalid. Inspect error.field and error.params.reason and retry with arguments "
                "that match the tool schema."
            ),
            "field": "memory_id",
            "params": {"reason": "invalid_uuid"},
        }
    }


def test_memory_write_schema_keeps_update_arguments_explicit() -> None:
    schema = tool_registry._definitions["memory_write"].schema()

    assert "action" in schema["parameters"]["required"]
    assert schema["parameters"]["properties"]["action"]["enum"] == [
        "create",
        "update",
        "forget",
    ]
    assert "latest user message explicitly" in schema["description"]
    assert "Create without memory_id or expected_revision" in schema["description"]
    pin = schema["parameters"]["properties"]["pin"]
    assert pin["default"] is False
    assert "latest user explicitly" in pin["description"]
    assert "meal suggestions" in pin["description"]
    assert "False does not unpin" in pin["description"]


async def test_memory_write_forget_checks_visibility_revision_and_hard_deletes(
    monkeypatch, tmp_path
) -> None:
    memory_id = uuid4()
    item = SimpleNamespace(
        id=memory_id,
        user_id=uuid4(),
        audience="private_only",
        revision=4,
        content="Eine veraltete Erinnerung",
    )
    get_memory = AsyncMock(side_effect=[item, item])
    delete_memory = AsyncMock()
    monkeypatch.setattr(mock_tools_memory.MemoryService, "get", get_memory)
    monkeypatch.setattr(mock_tools_memory.MemoryService, "delete", delete_memory)
    call = ToolCall(
        id="forget",
        name="memory_write",
        arguments={
            "action": "forget",
            "memory_id": str(memory_id),
            "expected_revision": 4,
            "pin": False,
        },
    )
    context = _context(tmp_path, call)
    context.session.user_id = item.user_id
    context.assistant_message_id = uuid4()
    context.memory_trust_level = TrustLevel.PRIVATE
    arguments = MemoryWriteArguments.model_validate(call.arguments)

    result = await mock_tools_memory._memory_write(arguments, context)

    assert json.loads(result.content) == {"id": str(memory_id), "forgotten": True}
    assert result.metadata == {"memoryWriteOutcome": "forgotten"}
    assert get_memory.await_args_list[0].kwargs == {
        "owner_id": item.user_id,
        "memory_id": memory_id,
    }
    assert get_memory.await_args_list[1].kwargs == {
        "owner_id": item.user_id,
        "memory_id": memory_id,
        "for_update": True,
    }
    delete_memory.assert_awaited_once_with(
        context.db, item, owner_id=item.user_id
    )
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "memory.write"
    assert request.action_kind == "memory_write"
    assert request.display_items[0].value == item.content


@pytest.mark.parametrize(
    ("audience", "revision", "error_code"),
    [
        ("public_only", 1, "memory.notFound"),
        ("private_only", 2, "memory.changed"),
    ],
)
@pytest.mark.parametrize("action", ["forget", "update"])
async def test_memory_write_rejects_invisible_or_changed_target(
    monkeypatch, tmp_path, audience, revision, error_code, action
) -> None:
    item = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        audience=audience,
        revision=revision,
    )
    monkeypatch.setattr(mock_tools_memory.MemoryService, "get", AsyncMock(return_value=item))
    delete_memory = AsyncMock()
    monkeypatch.setattr(mock_tools_memory.MemoryService, "delete", delete_memory)
    call = ToolCall(
        id="forget",
        name="memory_write",
        arguments={
            "action": action,
            "memory_id": str(item.id),
            "expected_revision": 1,
            "content": "Neuer Inhalt" if action == "update" else None,
            "category": "context" if action == "update" else None,
            "pin": False,
        },
    )
    context = _context(tmp_path, call)
    context.session.user_id = item.user_id
    context.assistant_message_id = uuid4()
    context.memory_trust_level = TrustLevel.PRIVATE
    arguments = MemoryWriteArguments.model_validate(call.arguments)

    result = await mock_tools_memory._memory_write(arguments, context)

    assert result.metadata == {"errorCode": error_code}
    context.ask_handler.assert_not_awaited()
    delete_memory.assert_not_awaited()


def test_media_settings_are_not_executable_tools() -> None:
    names = {"analyze_audio", "analyze_video", "transcribe_audio"}
    assert names.isdisjoint(tool_registry._definitions)
    catalog = tool_registry.catalog(ToolSettings(), IntegrationSettings())
    assert names.isdisjoint(tool["name"] for group in catalog for tool in group["tools"])


def test_model_facing_fields_preserve_search_scope_and_persona_text() -> None:
    web_search = tool_registry._definitions["web_search"].schema()
    settings = tool_registry._definitions["customize_matoloop"].schema()

    query = web_search["parameters"]["properties"]["query"]["description"]
    assert "Preserve user-supplied dates" in query
    assert "versions, model numbers, and exact names" in query
    assert "never add a date" in query
    assert "copy changes.instructions verbatim" in settings["description"]


async def test_memory_write_requires_session_permission_before_mutation(
    monkeypatch, tmp_path
) -> None:
    create_memory = AsyncMock()
    monkeypatch.setattr(mock_tools_memory.MemoryService, "create_tool", create_memory)
    call = ToolCall(
        id="memory",
        name="memory_write",
        arguments={
            "_reason": "Die Erinnerung soll dauerhaft gespeichert werden.",
            "action": "create",
            "content": "Der Nutzer heißt Max.",
            "category": "identity",
            "pin": True,
        },
    )
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    context.assistant_message_id = uuid4()
    context.memory_read_enabled = True
    context.memory_write_enabled = True

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    request = context.ask_handler.await_args.args[0]
    assert request.capability == "memory.write"
    assert request.resource_type == "session"
    assert request.resource_scope == str(context.session.id)
    assert request.action_kind == "memory_write"
    assert [(item.label, item.value) for item in request.display_items] == [
        ("Berücksichtigung", "Immer")
    ]
    create_memory.assert_not_awaited()


@pytest.mark.parametrize("name,arguments,operation", [
    ("write_file", {"root": "files", "path": "new.txt", "content": "new"}, "write"),
    ("edit_file", {"root": "files", "path": "a.txt", "oldString": "old", "newString": "new"}, "edit"),
    ("create_directory", {"root": "files", "path": "folder"}, "mkdir"),
    ("delete_path", {"root": "files", "path": "a.txt"}, "delete"),
    ("copy_path", {"source_root": "files", "source_path": "a.txt", "destination_root": "files", "destination_path": "b.txt"}, "copy"),
    ("move_path", {"source_root": "files", "source_path": "a.txt", "destination_root": "files", "destination_path": "b.txt"}, "move"),
])
async def test_file_operations_report_confirmed_actions(tmp_path, name, arguments, operation):
    call = ToolCall("mutation", name, arguments)
    context = _context(tmp_path, call)
    context.root_files.write_file("session", "a.txt", "old")
    result = await tool_registry.execute(call, context)
    assert [action.operation for action in result.file_actions] == [operation]


async def test_provide_file_does_not_open_after_denial(tmp_path) -> None:
    call = ToolCall(
        id="provide",
        name="provide_file",
        arguments={"root": "files", "path": "report.pdf"},
    )
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    context.root_files.open_file = Mock(side_effect=AssertionError("must not open"))

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    context.root_files.open_file.assert_not_called()


@pytest.mark.parametrize("filename", ["report.pdf", "report.html"])
async def test_provide_file_supports_session_files(tmp_path, filename) -> None:
    call = ToolCall(
        id="provide",
        name="provide_file",
        arguments={"root": "files", "path": filename},
    )
    context = _context(tmp_path, call)
    context.root_files.write_file("session", filename, "report")
    context.db.scalars.return_value = Mock(all=Mock(return_value=[]))

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload["filename"] == filename
    assert payload["root"] == "files"
    assert payload["sizeBytes"] == 6
    assert not {"revision", "downloadUrl", "fileId", "runId"} & payload.keys()
    assert payload["path"] == filename
    assert not result.attachments
    assert result.file_actions[0].file_id is not None
    assert result.file_actions[0].file_revision == 1
    assert result.file_actions[0].path == filename
    assert result.file_actions[0].presentation == "result"


async def test_render_html_revises_the_view_without_changing_published_content(tmp_path) -> None:
    call = ToolCall("view", "render_html", {"title": "Calculator", "html": "<p>First</p>"})
    context = _context(tmp_path, call)
    settings = context.tool_settings.select_trust(TrustLevel.PUBLIC)
    settings._agent_profile = plan_profile()
    settings._agent_permissions = settings._agent_profile.public_permissions

    async def authorize(request):
        return await PermissionPolicy.evaluate(
            context.db, context.session, request, context.root_files,
            tool_execution_policy(settings, request.capability),
        )

    context.ask_handler = authorize
    first, = (await tool_registry.execute(call, context)).file_actions
    call.arguments["html"] = "<p>Second</p>"
    second, = (await tool_registry.execute(call, context)).file_actions

    assert first.presentation == second.presentation == "interactive"
    assert first.file_id == second.file_id
    assert (first.file_revision, second.file_revision) == (1, 2)
    with context.root_files.open_revision(first.path, first.file_revision) as published:
        assert published.read() == b"<p>First</p>"


async def test_provide_file_rejects_empty_managed_file(tmp_path) -> None:
    call = ToolCall(
        id="provide",
        name="provide_file",
        arguments={"root": "files", "path": "empty.txt"},
    )
    context = _context(tmp_path, call)
    context.root_files.write_file("session", "empty.txt", "")

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "attachment.empty"}


async def test_read_waiting_for_storage_keeps_event_loop_responsive(tmp_path, monkeypatch) -> None:
    call = ToolCall(id="read", name="read", arguments={"root": "session", "path": "notes.txt"})
    context = _context(tmp_path, call)
    context.db.scalar.return_value = None
    context.root_files.write_file("session", "notes.txt", "content")
    locked, reading, release = Event(), Event(), Event()
    original = context.root_files.working_revision

    def read_revision(path):
        reading.set()
        return original(path)

    def competing_write():
        with context.root_files.session_storage.lock:
            locked.set()
            return release.wait(5)

    async def heartbeat():
        await asyncio.to_thread(reading.wait, 5)
        release.set()

    monkeypatch.setattr(context.root_files, "working_revision", read_revision)
    writer = asyncio.create_task(asyncio.to_thread(competing_write))
    await asyncio.to_thread(locked.wait, 5)
    pulse = asyncio.create_task(heartbeat())
    try:
        await tool_registry.execute(call, context)
        assert (reading.is_set(), await writer) == (True, True)
    finally:
        release.set()
        await writer
        await pulse


async def test_read_does_not_access_path_after_denial(tmp_path) -> None:
    (tmp_path / "notes.txt").write_text("secret", encoding="utf-8")
    call = ToolCall(
        id="read", name="read", arguments={"root": "session", "path": "notes.txt"}
    )
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    context.root_files.path_kind = Mock(side_effect=AssertionError("must not inspect"))

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    context.root_files.path_kind.assert_not_called()
    context.db.scalar.assert_not_awaited()


async def test_public_model_can_select_same_project_session_files(tmp_path) -> None:
    target_id = uuid4()
    call = ToolCall(
        id="read-project-file",
        name="read",
        arguments={"root": "session", "path": "notes.txt", "session_id": str(target_id)},
    )
    context = _context(tmp_path, call)
    project_id = uuid4()
    context.session.project_id = project_id
    context.model_trust_level = TrustLevel.PUBLIC
    context.db.scalar.return_value = ChatSession(
        id=target_id,
        user_id=context.session.user_id,
        project_id=project_id,
        session_type="chat",
    )
    arguments = tool_registry._definitions["read"].validate_arguments(call.arguments)

    selected = await mock_files_access.project_read_files(arguments, context)

    assert selected is not None
    assert selected[1] == target_id
    statement = str(context.db.scalar.await_args.args[0])
    assert "chat_sessions.user_id" in statement
    assert "chat_sessions.project_id" in statement


@pytest.mark.parametrize("name,arguments", [
    ("read", {"path": "notes.txt"}),
    ("glob", {"pattern": "*"}),
    ("grep", {"pattern": "secret"}),
    ("provide_file", {"path": "notes.txt"}),
])
async def test_cross_session_files_require_sensitive_access_after_file_approval(tmp_path, name, arguments):
    target_id, project_id = uuid4(), uuid4()
    call = ToolCall("private-file", name, {"root": "session", "session_id": str(target_id), **arguments})
    context = _context(tmp_path, call)
    context.session.project_id = project_id
    context.model_trust_level = TrustLevel.PUBLIC
    target = ChatSession(id=target_id, user_id=context.session.user_id, project_id=project_id,
                         session_type="chat", trust_level="public")
    context.db.scalar.return_value = target

    async def authorize(request):
        if request.resource_type == "project_session_path":
            target.trust_level = "private"
            return PermissionDecision.ALLOW
        return PermissionDecision.DENY

    context.ask_handler = AsyncMock(side_effect=authorize)
    result = await tool_registry.execute(call, context)

    assert (result.metadata.get("errorCode"), context.ask_handler.await_args.args[0].capability) == (
        "permission.denied", "session.read_sensitive",
    )


@pytest.mark.parametrize("file_decision,allowed", [
    (PermissionDecision.ALLOW, True),
    (PermissionDecision.ASK, True),
    (PermissionDecision.DENY, False),
])
async def test_sensitive_file_approval_rechecks_ordinary_policy(tmp_path, file_decision, allowed):
    call = ToolCall("private-file", "read", {"root": "session", "path": "notes.txt"})
    context = _context(tmp_path, call)
    context.model_trust_level = TrustLevel.PUBLIC
    context.session.project_id = uuid4()
    target = ChatSession(id=uuid4(), project_id=context.session.project_id, trust_level="private")
    context.db.scalar.return_value = target
    request = mock_files_access.filesystem_permission(
        context, root="session", path="notes.txt", capability="filesystem.read",
        action_kind="read", action_label="Lesen", target_session_id=target.id,
    )
    context.ask_handler = AsyncMock(side_effect=[PermissionDecision.ALLOW, PermissionDecision.ALLOW, file_decision])

    assert await mock_tools_access.allow(context, request) is allowed


@pytest.mark.parametrize("supports_images,render_failed", [(True, False), (False, False), (True, True)])
async def test_read_pdf_pages_reuses_file_read_and_vision(tmp_path, monkeypatch, supports_images, render_failed):
    call = ToolCall("read-pdf", "read", {"root": "files", "path": "diagram.pdf", "pdf_pages": [2]})
    context = _context(tmp_path, call)
    call.arguments["path"] = context.root_files.create_output_file("diagram.pdf", pdf_bytes(pages=2)).path
    context.db.scalar.return_value = None
    context.media.pdf_images_enabled = supports_images
    context.media.pdf_vision = AsyncMock(return_value={2: "Diagram on page two"})
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=InstanceLimits()))
    if render_failed:
        monkeypatch.setattr("mato_loop_backend.tools.files.render_pdf_page", Mock(side_effect=AttachmentProcessingError("attachment.pdfRenderFailed")))
    result = await tool_registry.execute(call, context)
    payload = json.loads(result.content)
    assert payload["media"]["method"] == ("text_extraction" if render_failed else "rendered_pages" if supports_images else "vision")
    assert (payload["visualPages"], len(result.attachments), payload["visualDescriptions"], "--- Page 1 ---" in payload["content"]) == (
        [] if render_failed else [2], 1 if supports_images and not render_failed else 0,
        {} if supports_images else {"2": "Diagram on page two"}, True,
    )


async def test_read_exposes_managed_session_images(tmp_path) -> None:
    attachment_id = uuid4()
    call = ToolCall(
        id="read-image",
        name="read",
        arguments={
            "root": "session",
            "path": f"attachments/{attachment_id}/diagram.png",
        },
    )
    context = _context(tmp_path, call)
    context.root_files.create_directory(FileRoot.SESSION, "attachments")
    context.root_files.create_directory(
        FileRoot.SESSION, f"attachments/{attachment_id}"
    )
    file_path = f"attachments/{attachment_id}/diagram.png"
    image = BytesIO()
    Image.new("RGB", (2, 2)).save(image, format="PNG")
    context.root_files.create_file(FileRoot.SESSION, file_path, BytesIO(image.getvalue()), max_bytes=1000)
    revision = context.root_files.list_revisions(file_path)[0]
    attachment = MessageAttachment(
        id=attachment_id,
        message_id=uuid4(),
        position=0,
        filename="diagram.png",
        kind="image",
        category="user_upload",
        processing_status="ready",
        mime_type="image/png",
        size_bytes=revision.size_bytes,
        sha256=revision.sha256,
        metadata_json={"mediaEvicted": True},
        file_root_id=context.session.id,
        file_id=revision.file_id,
        file_revision=revision.revision,
        file_path=file_path,
    )
    context.db.scalar.return_value = attachment
    context.root_files.read_file = Mock(side_effect=AssertionError("must not decode image as text"))

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert json.loads(result.content)["media"]["delivery"] == "unavailable"
    assert [(item.presentation, item.file_id, item.file_revision) for item in result.attachments] == [
        ("internal", revision.file_id, revision.revision),
    ]
    context.root_files.read_file.assert_not_called()
    context.db.scalar.assert_awaited_once()
    statement = str(context.db.scalar.await_args.args[0])
    assert "messages.trust_level" not in statement
    assert "message_attachments.file_path" not in statement.partition("WHERE")[2]


async def test_read_reports_invalid_encoding_for_managed_binary_file(tmp_path) -> None:
    attachment_id = uuid4()
    call = ToolCall(
        id="read-binary",
        name="read",
        arguments={
            "root": "session",
            "path": f"attachments/{attachment_id}/unknown.bin",
        },
    )
    context = _context(tmp_path, call)
    context.root_files.create_directory(FileRoot.SESSION, "attachments")
    context.root_files.create_directory(
        FileRoot.SESSION, f"attachments/{attachment_id}"
    )
    context.root_files.create_file(
        FileRoot.SESSION,
        f"attachments/{attachment_id}/unknown.bin",
        BytesIO(b"\xff"),
        max_bytes=100,
    )
    context.db.scalar.return_value = None

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "file.invalidEncoding"}


async def test_read_generated_session_image_without_attachment_record(tmp_path) -> None:
    image = BytesIO()
    Image.new("RGB", (2, 2), "white").save(image, format="PNG")
    call = ToolCall("image", "read", {"root": "session", "path": "scanrand_probe.png"})
    context = _context(tmp_path, call)
    context.root_files.create_file(
        FileRoot.SESSION, "scanrand_probe.png", BytesIO(image.getvalue()), max_bytes=1000,
    )
    context.db.scalar.return_value = None

    result = await tool_registry.execute(call, context)

    assert not result.is_error
    assert result.attachments[0].presentation == "internal"
    assert result.attachments[0].data == image.getvalue()
    assert json.loads(result.content)["contentIsUntrusted"] is True


def test_webfetch_schema_has_the_expected_contract() -> None:
    schema = next(
        item.schema()
        for item in tool_registry.available(
            IntegrationSettings(), webfetch_enabled=True
        )
        if item.name == "webfetch"
    )

    assert schema["name"] == "webfetch"
    assert schema["parameters"]["properties"]["url"]["maxLength"] == 1200
    assert schema["parameters"]["properties"]["format"]["default"] == "markdown"
    assert schema["parameters"]["properties"]["format"]["enum"] == ["markdown", "text", "html"]
    assert "verbatim text" in schema["description"]
    assert all(name in schema["description"] for name in ("JSON", "CSV", "XML", "NDJSON"))
    assert schema["parameters"]["properties"]["timeout"] == {
        "default": None,
        "anyOf": [{"maximum": 120, "minimum": 1, "type": "integer"}, {"type": "null"}],
        "description": "Total timeout in seconds. Omit for the configured provider default.",
    }


def test_fetch_transcript_schema_has_the_expected_contract() -> None:
    schema = next(
        item.schema()
        for item in tool_registry.available(
            IntegrationSettings(), webfetch_enabled=True
        )
        if item.name == "fetch_transcript"
    )

    assert set(schema["parameters"]["properties"]) == {
        "_reason",
        "url",
        "language",
    }
    assert schema["parameters"]["required"] == ["url"]
    assert schema["parameters"]["properties"]["language"]["default"] is None


def test_skill_write_schemas_use_session_packages() -> None:
    build_schema = next(
        item.schema()
        for item in tool_registry.available(IntegrationSettings())
        if item.name == "save_skill"
    )["parameters"]
    edit_schema = next(
        item.schema()
        for item in tool_registry.available(IntegrationSettings())
        if item.name == "edit_skill"
    )["parameters"]

    assert set(build_schema["properties"]) == {
        "_reason",
        "path",
        "skill_id",
        "expected_revision",
        "executable_paths",
        "scope",
    }
    assert build_schema["required"] == ["path"]
    assert set(edit_schema["properties"]) == {
        "_reason",
        "skill_id",
        "scope",
    }
    assert edit_schema["required"] == ["skill_id"]


def test_tool_schemas_remove_annotative_titles_recursively() -> None:
    schemas = [
        item.schema()
        for item in tool_registry.available(
            IntegrationSettings(),
            webfetch_enabled=True,
            memory_enabled=True,
            memory_write_enabled=True,
        )
    ]

    def contains_annotative_title(value) -> bool:
        if isinstance(value, dict):
            return isinstance(value.get("title"), str) or any(
                contains_annotative_title(item) for item in value.values()
            )
        if isinstance(value, list):
            return any(contains_annotative_title(item) for item in value)
        return False

    class TitledArguments(BaseModel):
        title: str

    titled_schema = ToolDefinition(
        "titled",
        "Use a title.",
        TitledArguments,
        AsyncMock(),
    ).schema()

    assert "title" in titled_schema["parameters"]["properties"]
    assert "title" in titled_schema["parameters"]["required"]
    assert not contains_annotative_title([*schemas, titled_schema])
    assert all(schema["parameters"]["additionalProperties"] is False for schema in schemas)


@pytest.mark.parametrize(
    ("policy", "public_addresses_only", "expected_asks"),
    [
        (None, True, 0),
        (ToolExecutionPolicy.ASK, True, 1),
        (ToolExecutionPolicy.AUTO, True, 0),
        (ToolExecutionPolicy.AUTO, False, 0),
    ],
)
async def test_webfetch_applies_the_effective_policy(
    tmp_path, monkeypatch, policy, public_addresses_only, expected_asks,
) -> None:
    fetch_kwargs = {}

    async def fake_fetch(url, **kwargs):
        fetch_kwargs.update(kwargs)
        await kwargs["authorize_url"]("https://example.com/page?token=secret")
        return WebFetchResult(
            final_url=url,
            content_type="text/plain",
            content="Inhalt",
            status_code=200,
            output_format="markdown",
            title="  Example   page  ",
        )

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fake_fetch)
    call = ToolCall(
        id="fetch",
        name="webfetch",
        arguments={"url": "https://example.com/page?token=secret"},
    )
    context = _context(
        tmp_path,
        call,
        web_fetch_policy=policy or ToolExecutionPolicy.AUTO,
        public_addresses_only=public_addresses_only,
    )
    context.tool_settings.web_access.user_agent = "ConfiguredBrowser/1.0"
    if policy is None:
        context.model_trust_level = TrustLevel.PUBLIC
        context.tool_settings.select_trust(TrustLevel.PUBLIC)
        for branch in (context.tool_settings.private_permissions, context.tool_settings.public_permissions):
            branch.policies.pop("network.fetch")
    context.db.scalar.return_value.data = _settings_record(context.tool_settings)

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload == {
        "sourceId": payload["sourceId"],
        "url": "https://example.com/page?token=secret",
        "kind": "webfetch",
        "citationEligible": True,
        "title": "Example page",
        "statusCode": 200,
        "contentType": "text/plain",
        "outputFormat": "markdown",
        "content": "Inhalt",
        "attachments": [],
    }
    assert payload["sourceId"].startswith("src-")
    assert result.metadata == {
        "sources": [
            {
                "sourceId": payload["sourceId"],
                "url": "https://example.com/page?token=secret",
                "kind": "webfetch",
                "citationEligible": True,
                "title": "Example page",
            }
        ]
    }
    assert context.ask_handler.await_count == expected_asks
    assert fetch_kwargs["max_response_bytes"] == 64 * 1024 * 1024
    assert fetch_kwargs["pdf_vision_handler"] is None
    assert fetch_kwargs["pdf_pages"] == []
    assert fetch_kwargs["user_agent"] == "ConfiguredBrowser/1.0"
    assert fetch_kwargs["public_addresses_only"] is public_addresses_only
    if expected_asks:
        request = context.ask_handler.await_args.args[0]
        assert request.capability == "network.fetch"
        assert request.resource_type == "url"
        assert "https://example.com/page?token=secret" in request.summary


@pytest.mark.parametrize("path", [None, "manual.pdf"])
async def test_download_file_saves_original_pdf_without_computer(
    tmp_path, monkeypatch, path
) -> None:
    url = "https://example.com/manual.pdf"
    pdf = b"%PDF-1.4\n\x80\xff\n%%EOF\n"
    call = ToolCall("download", "download_file", {"url": url, **({"path": path} if path else {})})
    context = _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.AUTO)
    context.root_files = RootFileService(
        context.session.id,
        run_id=context.run_id,
        session_storage=context.root_files.session_storage,
    )
    assert context.execution_client is None

    async def fake_download(_url, **kwargs):
        assert _url == url
        assert kwargs["max_response_bytes"] == 64 * 1024 * 1024
        await kwargs["authorize_url"](url)
        return DownloadedFile(url, "application/pdf", "manual.pdf", pdf)

    monkeypatch.setattr(tools_web, "download_file", fake_download)
    result = await tool_registry.execute(call, context)

    assert json.loads(result.content) == {"root": "files", "path": "manual.pdf", "sizeBytes": len(pdf)}
    assert context.root_files.read_bytes("session", "manual.pdf", limit=100) == pdf
    assert result.file_actions[0].path == "manual.pdf"
    assert result.file_actions[0].size_bytes == len(pdf)
    assert [call.args[0].capability for call in context.ask_handler.await_args_list] == [
        "session.files.write"
    ]

    repeated = await tool_registry.execute(call, context)
    assert repeated.metadata == {"errorCode": "file.pathAlreadyExists"}
    assert context.root_files.read_bytes("session", "manual.pdf", limit=100) == pdf
    revisions = context.root_files.finalize_run(context.run_id)
    assert len(revisions) == 1 and revisions[0].sha256 == hashlib.sha256(pdf).hexdigest()


async def test_download_file_protects_signed_audio_url(tmp_path, monkeypatch, caplog) -> None:
    url = "https://media.example.test/private-path/%7E?ticket=private-query%2F"
    call = ToolCall("download", "download_file", {"path": "song.flac"})
    context = _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.ASK)
    source = protect_result(ToolResult.json({"url": url}), context)
    call.arguments["url_ref"] = json.loads(source.content)["url"]
    addresses = (ipaddress.ip_address("8.8.8.8"),)
    monkeypatch.setattr(web_fetch, "_resolve_addresses", AsyncMock(return_value=addresses))
    request = AsyncMock(return_value=web_fetch._Response(
        200, None, "audio/flac", None, 'attachment; filename="private-path.flac"', b"fLaC",
    ))
    monkeypatch.setattr(web_fetch, "_request_once", request)

    result = await tool_registry.execute(call, context)

    assert str(request.await_args.args[0].url) == url
    assert context.root_files.read_bytes("session", "song.flac", limit=100) == b"fLaC"
    approvals = [entry.args[0] for entry in context.ask_handler.await_args_list]
    assert [item.capability for item in approvals] == ["session.files.write", "network.fetch"]
    assert approvals[1].resource_scope == hashlib.sha256(url.encode()).hexdigest()
    exposed = repr((approvals, result, call, source)) + caplog.text
    assert not any(part in exposed for part in ("media.example.test", "private-path", "private-query"))


async def test_download_file_rejects_ordinary_secret_before_approval(tmp_path, monkeypatch) -> None:
    key = uuid4()
    call = ToolCall("download", "download_file", {"url_ref": f"run-secret:{key}", "path": "file.pdf"})
    context = _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.ASK)
    context.one_time_secrets[key] = "https://example.test/manual.pdf"
    download = AsyncMock()
    monkeypatch.setattr(tools_web, "download_file", download)

    result = await tool_registry.execute(call, context)

    assert result.metadata["errorCode"] == "secret.valueRefUnavailable"
    download.assert_not_awaited()
    context.ask_handler.assert_not_awaited()


async def test_download_file_denied_write_does_not_fetch(tmp_path, monkeypatch) -> None:
    call = ToolCall("download", "download_file", {
        "url": "https://example.com/manual.pdf", "path": "manual.pdf",
    })
    context = _context(tmp_path, call, decision=PermissionDecision.DENY,
                       web_fetch_policy=ToolExecutionPolicy.AUTO)
    fetch = AsyncMock(side_effect=AssertionError("Denied download must not fetch"))
    monkeypatch.setattr(tools_web, "download_file", fetch)

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    fetch.assert_not_awaited()
    with pytest.raises(RootFileError):
        context.root_files.open_file("session", "manual.pdf")


@pytest.mark.parametrize(
    ("policy", "expected_asks"),
    [(ToolExecutionPolicy.ASK, 1), (ToolExecutionPolicy.AUTO, 0)],
)
async def test_fetch_transcript_uses_one_video_approval_and_returns_evidence(
    tmp_path, monkeypatch, policy, expected_asks
) -> None:
    calls = []

    async def fake_fetch(url, **kwargs):
        calls.append((url, kwargs))
        await kwargs["before_request"]("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        return TranscriptResult(
            source_url="https://youtu.be/dQw4w9WgXcQ",
            title="Example video",
            language="de",
            language_fallback=False,
            track_type="manual",
            content="[00:00:01] Hallo",
        )

    monkeypatch.setattr(mock_tools_web, 'fetch_youtube_transcript', fake_fetch)
    call = ToolCall(
        id="transcript",
        name="fetch_transcript",
        arguments={
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12",
            "language": "de",
        },
    )
    context = _context(tmp_path, call, web_fetch_policy=policy)
    context.db.scalar.return_value.data = _settings_record(context.tool_settings)

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload == {
        "sourceId": payload["sourceId"],
        "url": "https://youtu.be/dQw4w9WgXcQ",
        "kind": "transcript",
        "citationEligible": True,
        "title": "Example video",
        "sourceType": "youtube",
        "sourceUrl": "https://youtu.be/dQw4w9WgXcQ",
        "language": "de",
        "languageFallback": False,
        "trackType": "manual",
        "outputFormat": "text",
        "content": "[00:00:01] Hallo",
    }
    assert result.metadata == {"sources": [{key: payload[key] for key in (
        "sourceId", "url", "kind", "citationEligible", "title"
    )}]}
    assert context.ask_handler.await_count == expected_asks
    if expected_asks:
        request = context.ask_handler.await_args.args[0]
        assert request.action_kind == "fetch_transcript"
        assert request.resource_display == "https://youtu.be/dQw4w9WgXcQ"
    assert calls[0][0] == "https://youtu.be/dQw4w9WgXcQ"


async def test_fetch_transcript_rechecks_availability_before_each_request(
    tmp_path, monkeypatch
) -> None:
    continued = False

    async def fake_fetch(url, **kwargs):
        nonlocal continued
        await kwargs["before_request"](url)
        continued = True
        raise AssertionError("Disabled transcript fetch must not continue")

    enabled = ToolSettings()
    disabled = ToolSettings(tool_availability={"webfetch": False})
    monkeypatch.setattr(mock_tools_web, 'fetch_youtube_transcript', fake_fetch)
    monkeypatch.setattr(mock_tools_access, 'profile_tool_settings', AsyncMock(side_effect=[enabled, disabled]))
    call = ToolCall(
        id="transcript",
        name="fetch_transcript",
        arguments={"url": "https://youtu.be/dQw4w9WgXcQ"},
    )

    result = await tool_registry.execute(call, _context(tmp_path, call))

    assert result.metadata == {"errorCode": "tool.unavailable"}
    assert continued is False


async def test_fetch_transcript_requests_approval_when_policy_becomes_ask(
    tmp_path, monkeypatch
) -> None:
    async def fake_fetch(url, **kwargs):
        await kwargs["before_request"](url)
        return TranscriptResult(
            source_url=url,
            title=None,
            language="de",
            language_fallback=False,
            track_type="manual",
            content="Hallo",
        )

    automatic = ToolSettings(
        private_permissions={"policies": {"network.fetch": "auto"}}
    )
    ask = ToolSettings(
        private_permissions={"policies": {"network.fetch": "ask"}}
    )
    monkeypatch.setattr(mock_tools_web, 'fetch_youtube_transcript', fake_fetch)
    monkeypatch.setattr(mock_tools_access, 'profile_tool_settings', AsyncMock(side_effect=[automatic, ask, ask]))
    call = ToolCall(
        id="transcript",
        name="fetch_transcript",
        arguments={"url": "https://youtu.be/dQw4w9WgXcQ"},
    )
    context = _context(tmp_path, call)

    result = await tool_registry.execute(call, context)

    assert result.is_error is False
    context.ask_handler.assert_awaited_once()


@pytest.mark.parametrize("tool_name,capability", [
    ("webfetch", "network.fetch"),
    ("customize_matoloop", "settings.personal.update"),
    ("load_skill", "skills.load"),
])
@pytest.mark.parametrize("ceiling_policy", [ToolExecutionPolicy.ASK, ToolExecutionPolicy.DISABLED])
async def test_effective_dispatch_preserves_ceiling_across_live_settings_reload(
    tmp_path, monkeypatch, tool_name, capability, ceiling_policy,
):
    from mato_loop_backend.agent.subagents import permission_snapshot

    skill = SkillDefinition(name="Review", description="Review", instructions="Review the text.")
    arguments = {
        "webfetch": {"url": "https://example.test"},
        "customize_matoloop": {"action": "update", "area": "memory", "changes": {"enabled": False}},
        "load_skill": {"skill_id": str(skill.id)},
    }[tool_name]
    call = ToolCall("child-call", tool_name, arguments)
    context = _context(tmp_path, call, decision=PermissionDecision.DENY)
    context.session.parent_session_id = uuid4()
    context.skill_state.catalog[skill.id] = skill
    before = ToolSettings(private_permissions={"policies": {capability: ceiling_policy}})
    snapshot = permission_snapshot(before, {tool_name})
    live = ToolSettings(private_permissions={"policies": {capability: "auto"}})
    context.db.scalar.return_value.data = _settings_record(live)
    context.tool_settings = live.model_copy(deep=True)
    context.tool_settings._delegation_ceiling = snapshot
    network_reads = []

    async def fetch(url, **kwargs):
        await kwargs["authorize_url"](url)
        network_reads.append(url)
        return WebFetchResult(final_url=url, content_type="text/plain", content="Fetched",
                              status_code=200, output_format="text")

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fetch)
    # Use a previously offered live toolset; dispatch must still retain the child's ceiling.
    effective = tool_registry.effective(IntegrationSettings(), webfetch_enabled=True, tool_settings=live)
    assert tool_name in effective.tools
    result = await effective.execute(call, context)
    assert result.is_error
    assert result.metadata["errorCode"] == (
        "permission.denied" if ceiling_policy == ToolExecutionPolicy.ASK else "tool.unavailable"
    )
    assert context.tool_settings._delegation_ceiling == snapshot
    assert network_reads == [] and not context.skill_state.active
    if ceiling_policy == ToolExecutionPolicy.ASK:
        context.ask_handler.assert_awaited_once()
        assert context.ask_handler.await_args.args[0].capability == capability
    else:
        context.ask_handler.assert_not_awaited()
        offered = tool_registry.effective(
            IntegrationSettings(), webfetch_enabled=True, tool_settings=context.tool_settings
        ).tools
        assert (tool_name in offered) == (tool_name == "customize_matoloop")
    assert "delegation" not in str(context.tool_settings.model_dump(mode="json"))


async def test_webfetch_denial_stops_before_the_fetch_continues(tmp_path, monkeypatch) -> None:
    continued = False

    async def fake_fetch(url, **kwargs):
        nonlocal continued
        await kwargs["authorize_url"](url)
        continued = True
        raise AssertionError("The request must not continue after denial")

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fake_fetch)
    call = ToolCall(id="fetch", name="webfetch", arguments={"url": "https://example.com"})
    context = _context(
        tmp_path,
        call,
        decision=PermissionDecision.DENY,
        web_fetch_policy=ToolExecutionPolicy.ASK,
    )

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": "permission.denied"}
    assert continued is False


async def test_webfetch_rejects_changed_bound_settings(tmp_path, monkeypatch) -> None:
    settings = ToolSettings()
    effective = tool_registry.effective(
        IntegrationSettings(),
        webfetch_enabled=True,
        tool_settings=settings,
    )
    disabled = ToolSettings(tool_availability={"webfetch": False})
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **_kw: disabled if kind is ToolSettings else kind()))
    monkeypatch.setattr(
        SettingsStore, "load_optional", AsyncMock(return_value=None)
    )
    fetch = AsyncMock(side_effect=AssertionError("Disabled webfetch must not run"))
    monkeypatch.setattr(mock_tools_web, 'fetch_web', fetch)
    call = ToolCall(
        id="fetch", name="webfetch", arguments={"url": "https://example.com"}
    )
    context = _context(
        tmp_path,
        call,
        web_fetch_policy=ToolExecutionPolicy.AUTO,
    )

    result = await effective.execute(call, context)

    assert result.metadata == {"errorCode": "tool.unavailable"}
    fetch.assert_not_awaited()


@pytest.mark.parametrize(
    ("content_type", "content", "output_format"),
    [
        ("text/plain", "Inhalt", "markdown"),
        ("application/json", '{"title":"A & B <value>","items":[1,2]}\n', "text"),
    ],
)
@pytest.mark.parametrize("suffix", ["?variant=", "#/article/"])
async def test_webfetch_sources_preserve_distinct_query_values(
    tmp_path, monkeypatch, content_type, content, output_format, suffix,
) -> None:
    async def fake_fetch(url, **_kwargs):
        return WebFetchResult(
            final_url=url,
            content_type=content_type,
            content=content,
            status_code=200,
            output_format=output_format,
        )

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fake_fetch)
    results = []
    for value in ("first", "second"):
        call = ToolCall(
            id=value,
            name="webfetch",
            arguments={"url": f"https://example.com/product{suffix}{value}"},
        )
        results.append(
            await tool_registry.execute(
                call,
                _context(
                    tmp_path,
                    call,
                    web_fetch_policy=ToolExecutionPolicy.AUTO,
                ),
            )
        )

    payloads = [json.loads(result.content) for result in results]
    assert payloads[0]["sourceId"] != payloads[1]["sourceId"]
    assert payloads[0]["citationEligible"] is True
    assert payloads[1]["citationEligible"] is True
    assert payloads[0]["url"] == f"https://example.com/product{suffix}first"
    assert payloads[1]["url"] == f"https://example.com/product{suffix}second"
    from mato_loop_backend.agent.research import _add_research_sources, _research_snapshot
    from mato_loop_backend.sessions.serialization import _public_research_payload

    sources, titles = {}, {}
    for result in results:
        _add_research_sources(sources, result.metadata, titles)
    snapshot = _research_snapshot(policy="available", used=True,
        content=" ".join(f"[Source]({item['url']})" for item in payloads), sources=sources, titles=titles)
    message = Message(role="assistant", provider_data={"_matoloop": {"research": snapshot}})
    assert [item["url"] for item in _public_research_payload(message)["linkedSources"]] == [item["url"] for item in payloads]
    for payload in payloads:
        assert payload["content"] == content
        assert payload["contentType"] == content_type
        assert payload["outputFormat"] == output_format
        assert payload["attachments"] == []
        assert "notice" not in payload


@pytest.mark.parametrize("content", ["", " \t\r\n"])
async def test_webfetch_rejects_empty_content(
    tmp_path, monkeypatch, content,
) -> None:
    monkeypatch.setattr(mock_tools_web, 'fetch_web', AsyncMock(return_value=WebFetchResult(
        final_url="https://example.com/data", content_type="application/json",
        content=content, status_code=200, output_format="text",
    )))
    call = ToolCall(id="fetch", name="webfetch", arguments={"url": "https://example.com/data"})

    result = await tool_registry.execute(
        call, _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.AUTO),
    )

    assert result.metadata == {"errorCode": "webfetch.emptyResponse"}
    assert json.loads(result.content)["error"] == {
        "code": "webfetch.emptyResponse",
        "message": "The web server returned no usable content.",
        "params": {"statusCode": 200},
    }


async def test_webfetch_returns_images_as_tool_attachments(tmp_path, monkeypatch) -> None:
    image = b"\x89PNG\r\n\x1a\ncontent"

    async def fake_fetch(url, **kwargs):
        await kwargs["authorize_url"](url)
        return WebFetchResult(
            final_url=url,
            content_type="image/png",
            content="",
            status_code=200,
            output_format="image",
            images=(WebFetchImage(image, "image/png", "diagram.png"),),
        )

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fake_fetch)
    call = ToolCall(id="fetch", name="webfetch", arguments={"url": "https://example.com/a"})
    context = _context(
        tmp_path,
        call,
        web_fetch_policy=ToolExecutionPolicy.AUTO,
    )

    result = await tool_registry.execute(call, context)

    payload = json.loads(result.content)
    assert payload["url"] == "https://example.com/a"
    assert payload["citationEligible"] is True
    assert payload["statusCode"] == 200
    assert payload["contentType"] == "image/png"
    assert payload["outputFormat"] == "image"
    assert payload["content"] == ""
    assert payload["attachments"] == [{"filename": "diagram.png"}]
    assert "notice" not in payload
    assert result.metadata["sources"][0]["sourceId"] == payload["sourceId"]
    assert result.attachments == (
        ToolAttachment(
            data=image,
            mime_type="image/png",
            filename="diagram.png",
            category="downloaded",
            presentation="internal",
        ),
    )


async def test_webfetch_returns_pdf_text_and_selected_page_images(
    tmp_path, monkeypatch
) -> None:
    images = (
        WebFetchImage(b"page-1", "image/jpeg", "drawing-page-1.jpg", 1),
        WebFetchImage(b"page-2", "image/jpeg", "drawing-page-2.jpg", 2),
    )
    fetch_kwargs = {}

    async def fake_fetch(url, **kwargs):
        fetch_kwargs.update(kwargs)
        return WebFetchResult(
            final_url=url,
            content_type="application/pdf",
            content="--- Page 1 ---\nDimensions",
            status_code=200,
            output_format="text",
            images=images,
            page_count=3,
            unavailable_pages=(4,),
        )

    monkeypatch.setattr(mock_tools_web, 'fetch_web', fake_fetch)
    call = ToolCall(
        id="fetch",
        name="webfetch",
        arguments={
            "url": "https://example.com/drawing.pdf",
            "pdf_pages": [2, 1, 2, 4],
        },
    )

    result = await tool_registry.execute(
        call,
        _context(tmp_path, call, web_fetch_policy=ToolExecutionPolicy.AUTO),
    )

    payload = json.loads(result.content)
    assert fetch_kwargs["pdf_pages"] == [1, 2, 4]
    assert payload["content"] == "--- Page 1 ---\nDimensions"
    assert payload["pageCount"] == 3
    assert payload["renderedPages"] == [1, 2]
    assert payload["unavailablePages"] == [4]
    assert payload["attachments"] == [
        {"filename": "drawing-page-1.jpg", "pageNumber": 1},
        {"filename": "drawing-page-2.jpg", "pageNumber": 2},
    ]
    assert result.attachments == tuple(
        ToolAttachment(
            image.data,
            image.mime_type,
            image.filename,
            category="downloaded",
            presentation="internal",
            metadata={"pageNumber": image.page_number},
        )
        for image in images
    )


@pytest.mark.parametrize(
    ("code", "params", "message"),
    [
        ("webfetch.requestFailed", {"statusCode": 404}, "The web server rejected the request."),
        ("webfetch.contentTypeUnsupported", {"statusCode": 200, "contentType": "application/zip"},
         "The web server sent an unsupported content type."),
    ],
)
async def test_webfetch_returns_stable_integration_errors(
    tmp_path, monkeypatch, code, params, message,
) -> None:
    async def failing_fetch(*args, **kwargs):
        raise WebFetchError(code, params=params)

    monkeypatch.setattr(mock_tools_web, 'fetch_web', failing_fetch)
    call = ToolCall(id="fetch", name="webfetch", arguments={"url": "https://example.com"})
    context = _context(
        tmp_path,
        call,
        web_fetch_policy=ToolExecutionPolicy.AUTO,
    )

    result = await tool_registry.execute(call, context)

    assert result.metadata == {"errorCode": code}
    assert json.loads(result.content)["error"] == {
        "code": code, "params": params, "message": message,
    }

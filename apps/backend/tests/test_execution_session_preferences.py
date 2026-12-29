from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_support import _effective_execution_operations
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.api.routes.sessions import (
    SessionUpdateRequest,
    _session_payload,
    update_session,
)
from mato_loop_backend.execution import (
    DirectoryResult,
    ExecutionClient,
    ExecutionClientError,
    execution_agent_connections,
)
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.memory.episode_indexing import EpisodeIndexService
from mato_loop_backend.models import AgentRun, ChatSession, ExecutionAgent, Message, PermissionGrant
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    execution_directory_permission,
)
from mato_loop_backend.sessions.service import (
    SessionServiceError,
    add_directory_grant,
    remember_computer_directory,
    resolve_computer_switch,
    validate_execution_preferences,
)
from mato_loop_backend.settings import (
    AiSettings,
    GeneralSettings,
    SettingsStore,
    ToolExecutionPolicy,
    TrustLevel,
)
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelConfig,
    build_profile,
    general_profile,
    interactive_profile,
    plan_profile,
)

pytestmark = pytest.mark.usefixtures("no_active_voice", "mock_db_settings")


def _agent(user_id=None, **values):
    return ExecutionAgent(
        id=uuid4(),
        user_id=user_id or uuid4(),
        alias="Desktop",
        token_hash="a" * 64,
        revision=7,
        operations=["filesystem.list", "filesystem.read", "filesystem.write"],
        home_directory="/home/user",
        **{
            "home_filesystem_policy": "auto",
            "external_filesystem_policy": "ask",
            "home_shell_enabled": True,
            "external_shell_enabled": True,
            **values,
        },
    )


@pytest.mark.parametrize("profile", [plan_profile(), build_profile(), interactive_profile(), plan_profile().model_copy(update={"id": uuid4(), "base_profile_id": plan_profile().id})])
@pytest.mark.parametrize("problem,code", [
    ("missing", "session.computerRequired"), ("offline", "session.computerOffline"),
    ("old_grep", "session.computerOperationsMissing"), ("directory", "session.directoryRequired"),
    ("unreachable", "session.directoryUnavailable"), ("foreign", "executionAgent.unavailable"),
    ("revoked", "executionAgent.unavailable"),
])
async def test_coding_preflight_requires_usable_owned_computer(monkeypatch, profile, problem, code):
    from mato_loop_backend.execution import ExecutionClientError

    session = ChatSession(id=uuid4(), user_id=uuid4(), agent_profile_id=profile.id)
    agent = _agent(session.user_id if problem != "foreign" else uuid4())
    if problem == "revoked":
        agent.revoked_at = datetime.now(UTC)
    run = AgentRun(session_id=session.id, agent_profile_id=profile.id,
                   execution_agent_id=None if problem == "missing" else agent.id,
                   current_directory_snapshot=None if problem == "directory" else "/home/user")
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, _id, **kwargs: session if model is ChatSession else agent
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_agent_profile", AsyncMock(return_value=profile))
    operations = {"filesystem.resolve", "filesystem.read", "filesystem.glob", "filesystem.grep.extended", "filesystem.write"}
    if problem == "old_grep":
        operations.remove("filesystem.grep.extended")
        operations.add("filesystem.grep.options")
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _id: None if problem == "offline" else operations)
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(side_effect=ExecutionClientError("file.pathNotFound")))
    with pytest.raises(AgentRunError, match=code):
        await AgentRuntime._prepare_run(db, run)


@pytest.mark.parametrize("profile", [general_profile(), plan_profile(), build_profile(), interactive_profile()])
@pytest.mark.parametrize("sleeping", [False, True])
async def test_preflight_allows_general_without_computer_and_coding_with_computer(monkeypatch, profile, sleeping):
    session = ChatSession(id=uuid4(), user_id=uuid4(), agent_profile_id=profile.id)
    agent = _agent(session.user_id, integrated=sleeping)
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    run = AgentRun(session_id=session.id, agent_profile_id=profile.id, model_config_id=model.id,
                   execution_agent_id=agent.id if sleeping or profile.id != general_profile().id else None,
                   current_directory_snapshot="/home/user")
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = lambda model, _id, **kwargs: session if model is ChatSession else agent
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_agent_profile", AsyncMock(return_value=profile))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    operations = {"filesystem.resolve", "filesystem.read", "filesystem.glob", "filesystem.grep.extended", "filesystem.write"}

    async def wake(_db, target):
        target.revision += 1
        return True

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(integratedComputerEnabled=True)))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.ensure_awake", wake)
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: operations if not sleeping or agent.revision == 8 else None)
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(return_value=DirectoryResult(path="/home/user")))
    await AgentRuntime._prepare_run(db, run)
    if sleeping:
        assert (run.execution_agent_revision, run.execution_operations) == (8, sorted(operations))


@pytest.mark.parametrize("tier", [0, 1, 2, 3, "changed", "failed"])
async def test_adaptive_preflight_binds_the_run_not_the_session(monkeypatch, tier):
    from mato_loop_backend.agent import adaptive
    from mato_loop_backend.sessions.trust import handoff_model_binding

    local = LlmProviderConfig(name="Local", adapter_type="openai-compatible", trust_level=TrustLevel.PRIVATE,
                              pseudonymization_enabled=False)
    external = LlmProviderConfig(name="Remote", adapter_type="openai-compatible")
    quick = ModelConfig(provider_id=local.id, model_id="qwen4-35b-a3b")
    expert = ModelConfig(provider_id=external.id, model_id="kimi-for-coding")
    fast = {"model_id": str(quick.id), "reasoning_effort": "none"}
    owner = LlmProviderConfig(name="Router", adapter_type="adaptive", trust_level=TrustLevel.PRIVATE,
                              pseudonymization_enabled=False)
    virtual = ModelConfig(provider_id=owner.id, model_id="auto", trust_level=TrustLevel.PUBLIC, config={
        "classifier": fast, "fast": fast, "thorough": {"model_id": str(quick.id)},
        "expert": {"model_id": str(expert.id), "reasoning_effort": "high"},
    })
    ai = AiSettings(providers=[local, external, owner], models=[quick, expert, virtual])
    profile = general_profile()
    session = ChatSession(id=uuid4(), user_id=uuid4(), agent_profile_id=profile.id, model_config_id=virtual.id)
    run = AgentRun(id=uuid4(), session_id=session.id, model_config_id=virtual.id, trust_level="public")
    message = Message(id=uuid4(), session_id=session.id, role="user", content="Continue", created_at=datetime.now(UTC),
                      provider_data={"_matoloop": {"adaptiveBinding": handoff_model_binding(virtual, owner)}})
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = session
    db.scalar.return_value = None
    db.execute.return_value = Mock()
    db.execute.return_value.tuples.return_value.all.return_value = [("Plan it", "Change the label")]
    classify = AsyncMock(return_value=tier)
    monkeypatch.setattr(adaptive.adaptive_classifier, "classify", classify)
    monkeypatch.setattr(adaptive, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_agent_profile", AsyncMock(return_value=profile))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_effective_ai", AsyncMock(return_value=ai))
    if tier == "changed":
        virtual.config["fast"] = virtual.config["expert"]
        with pytest.raises(AgentRunError, match="session.queueContextChanged"):
            await AgentRuntime._prepare_run(db, run, input_message=message)
        classify.assert_not_awaited()
        return
    if tier == "failed":
        classify.side_effect = ValueError()
        with pytest.raises(AgentRunError, match="adaptive.classificationFailed"):
            await AgentRuntime._prepare_run(db, run, input_message=message)
        assert run.model_config_id == virtual.id
        return
    await AgentRuntime._prepare_run(db, run, input_message=message)
    target = expert if tier == 3 else quick
    assert session.model_config_id == virtual.id
    assert (run.model_config_id, run.model_name) == (target.id, target.model_id)
    assert run.trust_level == ("public" if tier == 3 else "private")
    assert run.pseudonymization_enabled is (tier == 3)
    for _ in range(2):
        adaptive.apply_run_target(ai, run, message.provider_data["_matoloop"])
        assert ai.reasoning_effort == {1: "none", 3: "high"}.get(tier)
    classify.assert_awaited_once()
    assert classify.await_args.kwargs["previous_turns"] == [("Plan it", "Change the label")]


def test_execution_session_models_define_agent_foreign_keys_and_jsonb_operations() -> None:
    session_agent_fk = next(iter(ChatSession.__table__.c.preferred_execution_agent_id.foreign_keys))
    run_agent_fk = next(iter(AgentRun.__table__.c.execution_agent_id.foreign_keys))
    assert session_agent_fk.ondelete == run_agent_fk.ondelete == "SET NULL"
    assert AgentRun.__table__.c.execution_operations.type.compile(
        dialect=postgresql.dialect()
    ) == "JSONB"


async def test_preferences_require_an_executor_for_current_directory() -> None:
    db = AsyncMock(spec=AsyncSession)
    with pytest.raises(SessionServiceError) as error:
        await validate_execution_preferences(db, uuid4(), None, "/project")
    assert error.value.field == "currentDirectory"
    db.scalar.assert_not_awaited()


async def test_first_message_cannot_defer_a_disabled_computer() -> None:
    agent = _agent(integrated=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    with pytest.raises(SessionServiceError, match="executionAgent.notFound"):
        await validate_execution_preferences(db, agent.user_id, agent.id, None, defer_unavailable=True)


async def test_first_message_resolves_home_after_initial_pairing(monkeypatch) -> None:
    agent = ExecutionAgent(id=uuid4(), user_id=uuid4(), integrated=True, home_filesystem_policy="auto")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent

    async def wake(_db, target):
        target.home_directory = "/home/user"
        return True

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(integratedComputerEnabled=True)))
    monkeypatch.setattr("mato_loop_backend.sessions.service.ensure_awake", wake)
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: frozenset({"filesystem.resolve"}))
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(return_value=DirectoryResult(path="/home/user")))
    assert await validate_execution_preferences(db, agent.user_id, agent.id, None, defer_unavailable=True) == ("/home/user", "auto")


async def test_preferences_resolve_absolute_directory_and_return_policy(monkeypatch) -> None:
    user_id = uuid4()
    agent = _agent(user_id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    request = AsyncMock(return_value=DirectoryResult(path="/home/user/project"))
    monkeypatch.setattr(ExecutionClient, "request", request)
    monkeypatch.setattr(
        execution_agent_connections,
        "snapshot",
        lambda _agent_id: frozenset({"filesystem.resolve"}),
    )

    assert await validate_execution_preferences(
        db, user_id, agent.id, "/home/user/project"
    ) == ("/home/user/project", "auto")
    request.assert_awaited_once_with(
        "filesystem.resolve", {"path": "/home/user/project"}, DirectoryResult
    )


async def test_preferences_reject_denied_external_directory(monkeypatch) -> None:
    user_id = uuid4()
    agent = _agent(user_id, external_filesystem_policy="deny")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(ExecutionClient, "request", AsyncMock(return_value=DirectoryResult(path="/srv")))
    monkeypatch.setattr(
        execution_agent_connections,
        "snapshot",
        lambda _agent_id: frozenset({"filesystem.resolve"}),
    )
    with pytest.raises(SessionServiceError) as error:
        await validate_execution_preferences(db, user_id, agent.id, "/srv")
    assert error.value.code == "permission.denied"


@pytest.mark.parametrize(("remote_error", "error_code"), [
    ("file.pathNotFound", "session.invalidWorkingDirectory"),
    ("executionAgent.timeout", "executionAgent.timeout"),
])
async def test_switch_does_not_replace_a_failed_path_with_home(monkeypatch, remote_error, error_code):
    user_id = uuid4()
    agent = _agent(user_id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    request = AsyncMock(side_effect=ExecutionClientError(remote_error))
    monkeypatch.setattr(ExecutionClient, "request", request)
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _id: frozenset({"filesystem.resolve"}))

    with pytest.raises(SessionServiceError, match=error_code):
        await validate_execution_preferences(db, user_id, agent.id, "/project", switching_computer=True)
    request.assert_awaited_once_with("filesystem.resolve", {"path": "/project"}, DirectoryResult)


@pytest.mark.parametrize("home_policy", ["auto", "deny"])
async def test_switch_uses_new_session_start_directory_when_source_path_is_missing(monkeypatch, home_policy):
    agent = _agent(home_filesystem_policy=home_policy)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: frozenset({"filesystem.resolve"}))
    request = AsyncMock(side_effect=[ExecutionClientError("file.pathNotFound"), DirectoryResult(path="/home/user")])
    monkeypatch.setattr(ExecutionClient, "request", request)

    result = await resolve_computer_switch(db, agent.user_id, agent.id, uuid4(), "/project", None)

    assert result == (("/home/user", "auto", False) if home_policy == "auto" else (None, None, False))


@pytest.mark.parametrize("worktree", [False, True])
async def test_switch_round_trip_keeps_local_path_or_remembers_worktree_subdirectory(monkeypatch, worktree):
    first = _agent()
    second = _agent(first.user_id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [second, first]
    path = "/home/user/repo/src"
    binding = {"mode": "worktree", "executionAgentId": str(first.id), "path": "/home/user/repo"} if worktree else None
    start = "/home/user" if worktree else path
    request = AsyncMock(side_effect=[DirectoryResult(path=start), DirectoryResult(path=path)])
    monkeypatch.setattr(ExecutionClient, "request", request)
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: frozenset({"filesystem.resolve"}))

    away, _, _ = await resolve_computer_switch(db, first.user_id, second.id, first.id, path, binding)
    directories = remember_computer_directory(None, first.id, path)
    back, _, restored = await resolve_computer_switch(
        db, first.user_id, first.id, second.id, away, binding, remembered_directory=directories[str(first.id)],
    )
    assert (away, back, restored, request.await_args_list[0].args[1]["path"]) == (start, path, True, start)


@pytest.mark.parametrize("remembered_result", [ExecutionClientError("file.pathNotFound"), DirectoryResult(path="/old")])
async def test_switch_uses_worktree_if_remembered_directory_is_missing_or_denied(monkeypatch, remembered_result):
    agent = _agent(external_filesystem_policy="deny")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: frozenset({"filesystem.resolve"}))
    request = AsyncMock(side_effect=[remembered_result, DirectoryResult(path="/home/user/worktree")])
    monkeypatch.setattr(ExecutionClient, "request", request)
    binding = {"mode": "worktree", "executionAgentId": str(agent.id), "path": "/home/user/worktree"}

    assert await resolve_computer_switch(
        db, agent.user_id, agent.id, uuid4(), "/other", binding, remembered_directory="/old",
    ) == ("/home/user/worktree", "auto", False)


@pytest.mark.parametrize("zone_policy", ["auto", "ask"])
@pytest.mark.parametrize("trust", list(TrustLevel))
async def test_directory_grant_is_bound_to_profile_and_model_trust(zone_policy, trust) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    profile_id = uuid4()
    agent_id = uuid4()

    await add_directory_grant(
        db,
        uuid4(),
        agent_id,
        "/srv/project",
        zone_policy,
        profile_id,
        trust.value,
    )

    grant = db.add.call_args.args[0]
    assert isinstance(grant, PermissionGrant)
    assert grant.agent_profile_id == profile_id
    assert grant.trust_level == trust.value

    session = ChatSession(id=grant.session_id, user_id=uuid4(), current_directory="/srv/project")
    agent = _agent(session.user_id, external_filesystem_policy=zone_policy)
    agent.id = agent_id
    db.scalar.return_value = agent
    db.scalars.return_value = Mock(all=Mock(return_value=[grant]))
    request = execution_directory_permission(agent_id, "/srv/project")
    roots = RootFileService(session.id)
    assert await PermissionPolicy.evaluate(
        db, session, request, roots, ToolExecutionPolicy.ASK,
        agent_profile_id=profile_id, trust_level=trust,
    ) == PermissionDecision.ALLOW
    db.scalars.return_value.all.return_value = []
    assert await PermissionPolicy.evaluate(
        db, session, request, roots, ToolExecutionPolicy.ASK,
        agent_profile_id=profile_id, trust_level=trust,
    ) == PermissionDecision.ASK

    db.reset_mock()
    await add_directory_grant(
        db,
        uuid4(),
        uuid4(),
        "/srv/project",
        "ask",
        profile_id,
        None,
    )
    db.add.assert_not_called()


@pytest.mark.parametrize("policy", [None, "deny"])
async def test_directory_grant_is_not_created_for_unavailable_zone(policy):
    db = AsyncMock(spec=AsyncSession)
    await add_directory_grant(db, uuid4(), uuid4(), "/srv/project", policy, uuid4(), "public")
    db.add.assert_not_called()
    db.scalar.assert_not_awaited()


def test_effective_operations_filter_directory_dependent_tools() -> None:
    run = AgentRun(
        execution_operations=[
            "filesystem.resolve",
            "filesystem.read",
            "integration.openscad.render",
            "shell.run",
        ]
    )
    assert _effective_execution_operations(run) == {
        "filesystem.resolve",
        "integration.openscad.render",
    }
    run.current_directory_snapshot = "/home/user"
    assert _effective_execution_operations(run) == set(run.execution_operations)


async def test_executor_preferences_can_change_without_moving_the_active_run(monkeypatch) -> None:
    from mato_loop_backend.agent.session_settings import apply_run_session_settings
    from mato_loop_backend.api.routes import sessions as routes
    from mato_loop_backend.sessions import service

    user_id = uuid4()
    agent = _agent(user_id)
    session = ChatSession(
        id=uuid4(),
        user_id=user_id,
        title="Test",
        memory_mode="disabled",
        web_search_policy="available",
        session_profile={},
        preferred_execution_agent_id=agent.id,
        current_directory="/home/user",
        workspace_mode="worktree",
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = session
    run = AgentRun(id=uuid4(), session_id=session.id, execution_agent_id=agent.id, current_directory_snapshot="/home/user")
    db.scalar.side_effect = [session.id, session, False]
    db.scalars.return_value = Mock(all=lambda: [run.id])
    monkeypatch.setattr(AgentRuntime, "_session_settings", {})
    monkeypatch.setattr(AgentRuntime, "_tasks", {run.id: SimpleNamespace(done=lambda: False)})
    monkeypatch.setattr(service, "load_effective_ai", AsyncMock(return_value=AiSettings()))
    monkeypatch.setattr(service, "validate_execution_preferences", AsyncMock(return_value=("/home/user/project", "ask")))
    monkeypatch.setattr(service, "add_directory_grant", AsyncMock())
    monkeypatch.setattr(routes, "_session_payload", AsyncMock(return_value={}))
    await update_session(session.id, SessionUpdateRequest(current_directory="/home/user/project"), SimpleNamespace(id=user_id), db)
    saved_directory = session.current_directory
    apply_run_session_settings(session, run)
    assert (saved_directory, session.current_directory) == ("/home/user/project", "/home/user")


async def test_session_payload_reports_connected_operations(monkeypatch) -> None:
    user_id = uuid4()
    agent = _agent(user_id)
    session = ChatSession(
        id=uuid4(),
        user_id=user_id,
        title="Test",
        memory_mode="disabled",
        preferred_execution_agent_id=agent.id,
        current_directory="/home/user",
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(
        execution_agent_connections,
        "snapshot",
        lambda _agent_id: frozenset({"filesystem.list", "filesystem.read"}),
    )
    payload = await _session_payload(db, session)
    assert payload["preferredExecutionAgentId"] == str(agent.id)
    assert payload["workspaceContext"] == {
        "executionAgentId": str(agent.id),
        "connected": True,
        "operations": ["filesystem.list", "filesystem.read"],
    }


@pytest.mark.parametrize("revoked", [False, True])
@pytest.mark.parametrize("conflicting_command", [False, True])
async def test_start_persists_rootless_executor_snapshot(monkeypatch, revoked, conflicting_command) -> None:
    user_id = uuid4()
    agent = _agent(user_id)
    if revoked:
        agent.revoked_at = datetime.now(UTC)
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="agent-model")
    settings = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    session = ChatSession(
        id=uuid4(),
        user_id=user_id,
        title="Test",
        model_config_id=model.id,
        preferred_execution_agent_id=agent.id,
        current_directory="/home/user/project",
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None, True, agent, True]
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(EpisodeIndexService, "enqueue", AsyncMock())
    monkeypatch.setattr(AgentRuntime, "_schedule_run", lambda _run: None)
    monkeypatch.setattr(
        ExecutionClient,
        "request",
        AsyncMock(return_value=DirectoryResult(path="/home/user/project")),
    )
    monkeypatch.setattr(
        execution_agent_connections,
        "snapshot",
        lambda _agent_id: frozenset({"filesystem.resolve", "filesystem.read"}),
    )
    if conflicting_command:
        db.execute.return_value = [("/home/user", {"_matoloop": {"codingCommand": {
            "name": "git-sync", "resources": ["/home/user"],
        }}}, None, uuid4(), "Other task", "running")]
    run = await AgentRuntime.start(db, session, "Work")
    assert run.execution_agent_id == agent.id
    assert run.current_directory_snapshot == "/home/user/project"
    assert run.execution_operations == ([] if revoked else ["filesystem.read", "filesystem.resolve"])


@pytest.mark.parametrize(("before_execution", "command_error"), [
    (False, None), (True, None),
    (False, "git.worktreeChanged"), (True, "git.worktreeChanged"),
])
async def test_retry_uses_current_computer_only_for_preflight_failure(monkeypatch, before_execution, command_error):
    session = ChatSession(id=uuid4(), user_id=uuid4(), current_directory="/home/user")
    agent = _agent(session.user_id)
    session.preferred_execution_agent_id = agent.id
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    session.model_config_id = model.id
    message = Message(id=uuid4(), session_id=session.id, role="user", content="Work")
    failed = AgentRun(id=uuid4(), session_id=session.id, input_message_id=message.id, status="failed", model_config_id=model.id, trust_level="public")
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = message
    db.scalar.return_value = agent
    monkeypatch.setattr(AgentRuntime, "_ensure_user_active", AsyncMock())
    monkeypatch.setattr(AgentRuntime, "_schedule_run", Mock())
    monkeypatch.setattr("mato_loop_backend.sessions.archive.is_session_archived", AsyncMock(return_value=False))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_agent_profile", AsyncMock(return_value=general_profile()))
    monkeypatch.setattr("mato_loop_backend.agent.runtime.load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _id: None)
    if command_error:
        from mato_loop_backend.agent.run_contracts import AgentRunError
        from mato_loop_backend.sessions.service import SessionServiceError

        message.content = "/git_merge"
        command_context = {"repository": session.current_directory}
        message.provider_data = {"_matoloop": {"codingCommand": {"name": "git_merge", "context": command_context}}}
        failed.execution_agent_id = agent.id
        failed.current_directory_snapshot = session.current_directory
        monkeypatch.setattr("mato_loop_backend.sessions.commands.prepare_command", AsyncMock(
            side_effect=SessionServiceError(409, command_error),
        ))
        with pytest.raises(AgentRunError, match=command_error):
            await AgentRuntime.retry(db, session, failed, before_execution=before_execution)
        return
    retried = await AgentRuntime.retry(db, session, failed, before_execution=before_execution)
    assert retried.execution_agent_id == (agent.id if before_execution else None)
    assert (message.provider_data["_matoloop"].get("executionStarted") is True) is not before_execution

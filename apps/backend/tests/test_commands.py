import re
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from mato_loop_backend.agent.projection import _summary_source, message_dict
from mato_loop_backend.api.routes.projects import ProjectRequest
from mato_loop_backend.messaging.sessions import session_help_sections
from mato_loop_backend.messaging.telegram import telegram_commands
from mato_loop_backend.models import (
    ChatSession,
    ExecutionAgent,
    Message,
    Project,
    UserAccount,
)
from mato_loop_backend.sessions.coding import (
    RepositoryResult,
    WorktreeRemovedResult,
    WorktreeResult,
    inspect_repository,
)
from mato_loop_backend.sessions.commands import (
    command_catalog,
    command_profile_id,
    parse_command,
    prepare_command,
    registered_commands,
)
from mato_loop_backend.sessions.git_commands import (
    COMMIT_INSTRUCTIONS,
    COMMIT_OUTPUT,
    COMMIT_RULES,
    IMPLEMENT_PLAN,
    LOCAL_COMPLETION,
    OUTPUT_FORMATS,
    OUTPUT_RULES,
    PUSH_PREFLIGHT_INSTRUCTIONS,
    REUSE_CHECKS,
    REVIEW_INSTRUCTIONS,
    validate_git_context,
)
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import AiSettings, TrustLevel
from mato_loop_backend.settings.models import PLAN_PROFILE_ID
from mato_loop_backend.tools.sessions import _message_item


def test_active_file_contract_accepts_json_computer_uuid():
    from mato_loop_backend.sessions.contracts import ActiveFileRequest

    agent_id = uuid4()
    payload = ActiveFileRequest.model_validate({
        "root": "workspace", "executionAgentId": str(agent_id), "path": "/file.txt",
        "sha256": "a" * 64, "dirty": True,
    })
    assert payload.execution_agent_id == agent_id


async def test_browser_and_telegram_share_portable_coding_commands(monkeypatch):
    assert set(OUTPUT_FORMATS) == {item.name for item in registered_commands() if item.name.startswith("git-")}
    assert {command.command for command in telegram_commands() if command.command.startswith("git_")} == {
        item.name.replace("-", "_") for item in registered_commands() if item.name.startswith("git-")
    }
    assert (parse_command("/git-review").name, parse_command("/git_review@my_bot").name) == ("git-review", "git-review")
    assert parse_command("Explain /git-merge") is None
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(side_effect=AssertionError("Catalog must not probe Git")))
    catalog = await command_catalog(AsyncMock(), ChatSession(user_id=uuid4()))
    assert {item["name"]: item["disabledReason"] for item in catalog if item["source"] == "git"} == dict.fromkeys(OUTPUT_FORMATS)
    web = {item["name"]: item for item in catalog}
    telegram = {item.command: item.description for item in telegram_commands()}
    help_sections = session_help_sections("telegram")
    assert [title for title, _ in help_sections] == ["Chat & Session", "Git-Workflows", "Weitere Git-Aktionen"]
    assert set(telegram) - set(name.replace("-", "_") for name in web) == {"unlink", "fork"}
    assert dict(help_sections[0][1])["/fork"] == telegram["fork"]
    assert set(web) >= {"new", "sessions", "use", "current", "stop", "help", "assistant-init"}
    assert dict(row for _, rows in help_sections for row in rows)["/use <ID>"] == web["use"]["description"] == telegram["use"]
    assert web["git-publish-pr"]["group"] == "git-workflows"
    assert [item["label"] for item in catalog if item["group"] == "git-workflows"] == [
        "Planen", "Umsetzen", "Prüfen", "Lokal mergen", "Mergen & pushen", "Pull Request",
    ]
    assert telegram["git_plan"] == web["git-plan"]["description"]
    assert web["git-review"]["group"] == web["git-push"]["group"] == "git-actions"
    assert "git-open-pr" not in web and "git_open_pr" not in telegram


async def test_publish_pr_alias_resolves_saved_commands_and_preserves_arguments_and_history():
    invocation = "/GIT_OPEN_PR@my_bot --commit only these changes"
    canonical = parse_command("/git-publish-pr")
    assert parse_command(invocation) is parse_command("/git-open-pr") is canonical
    session = ChatSession(id=uuid4(), user_id=uuid4())
    command = await prepare_command(AsyncMock(), session, canonical, invocation)
    assert command["name"] == "git-publish-pr"
    assert command["context"]["arguments"] == "--commit only these changes"
    message = Message(id=uuid4(), role="user", content=invocation,
                      provider_data={"_matoloop": {"codingCommand": {**command, "name": "git-open-pr"}}})
    assert message_payload(message)["content"] == invocation
    assert "Never push to the PR target" in message_dict(message)["content"]


@pytest.mark.parametrize("content", ["/plan", "/research lokale KI", "/compare https://example.com/ vs. Wiki.js"])
async def test_workflow_commands_reach_the_model_without_a_workspace_or_profile_switch(content):
    db = AsyncMock()
    session = ChatSession(user_id=uuid4(), agent_profile_id=PLAN_PROFILE_ID)
    definition = parse_command(content)
    assert definition.name in {item["name"] for item in await command_catalog(db, session) if item["source"] == "workflow"}
    assert command_profile_id(definition, PLAN_PROFILE_ID) == PLAN_PROFILE_ID
    command = await prepare_command(db, session, definition, content)
    message = Message(id=uuid4(), role="user", content=content, provider_data={"_matoloop": {"codingCommand": command}})
    assert definition.instructions in message_dict(message)["content"]
    assert message_payload(message)["commandPrompt"] == content


async def test_workflow_command_can_start_in_a_messenger_without_a_selected_session(monkeypatch):
    from mato_loop_backend.messaging import sessions
    from mato_loop_backend.models import MessagingEndpoint, MessagingInbox

    endpoint = MessagingEndpoint(id=uuid4(), user_id=uuid4(), provider="telegram")
    personal = ChatSession(id=uuid4(), user_id=endpoint.user_id)
    monkeypatch.setattr(sessions, "ensure_personal_chat", AsyncMock(return_value=personal))
    start = AsyncMock()
    monkeypatch.setattr(sessions.AgentRuntime, "start", start)
    await sessions.start_message(AsyncMock(), endpoint, MessagingInbox(id=uuid4()), "/plan", [])
    assert start.await_args.args[1:] == (personal, "/plan")


def test_git_merge_and_pr_follow_explicit_commit_message_rules():
    assert all(COMMIT_RULES in parse_command(f"/{name}").instructions for name in ("git-commit", "git-finish", "git-merge", "git-pr"))


def test_pr_preserves_the_branch_binding_for_retries_and_publishes_detached_work_explicitly():
    assert all(text in parse_command("/git-pr").instructions for text in (
        "existing branch/upstream mappings", "publish a technical worktree branch name only if explicitly selected",
        "Keep the current branch or detached HEAD; do not create a branch",
        "use it as the rebase target", "Pass the publication branch explicitly as the PR source",
        "Do not update the local target or merge the PR", PUSH_PREFLIGHT_INSTRUCTIONS,
    ))


def test_push_resolves_integrated_detached_and_named_work_without_requiring_a_pr():
    assert all(text in parse_command("/git-push").instructions for text in (
        "HEAD is contained in the local target", "publish the local target's current commit",
        "a non-technical current branch, in that order", "technical branches ask if no branch was selected",
        "no commit, fetch, merge, rebase or PR", PUSH_PREFLIGHT_INSTRUCTIONS,
    ))


@pytest.mark.parametrize("name", ["git-review", "git-finish", "git-merge", "git-pr", "git-check", "git-complete", "git-publish", "git-open-pr"])
def test_git_reviews_share_risk_and_simplicity_criteria_without_optional_blockers(name):
    instructions = parse_command(f"/{name}").instructions
    assert instructions.count(REVIEW_INSTRUCTIONS) == 1
    assert all(text in instructions for text in (
        "diff and new files", "producer to consumer", "Reuse unchanged evidence", "recheck the uncertain scope",
        "Run required checks not covered by valid results",
        REVIEW_INSTRUCTIONS, "concurrency and scaling at the expected load", "missing tests for risky logic",
        "significant performance problems", "smallest complete fix", "Optional simplifications do not block integration",
        "Require simplification only if the change creates a concrete, substantial maintenance burden",
    ))
    assert "unresolved findings" not in instructions and "Stop on concrete findings" not in instructions


@pytest.mark.parametrize("name", ["git-merge", "git-finish"])
def test_git_merge_prepares_the_workspace_before_requiring_a_clean_original(name):
    instructions = parse_command(f"/{name}").instructions
    assert instructions.index("Leave the original checkout unchanged during preparation") < instructions.index("Only before updating the original checkout")
    assert instructions.index("Only before updating the original checkout") < instructions.index("both clean working trees")
    assert "fast-forward-only merge" in instructions


@pytest.mark.parametrize("name", ["git-finish", "git-merge", "git-pr"])
def test_git_integration_rebases_only_own_unpublished_commits(name):
    from mato_loop_backend.sessions.git_commands import REBASE_INSTRUCTIONS

    assert REBASE_INSTRUCTIONS in parse_command(f"/{name}").instructions
    if name == "git-finish":
        assert "On the target branch, finish in this checkout" in parse_command(f"/{name}").instructions


def test_git_results_include_full_stored_commit_messages_even_when_integration_is_blocked():
    assert all(text in COMMIT_OUTPUT for text in (
        "full stored message from Git", "subject, body and trailers verbatim", "including commits made before a blocker",
    ))


@pytest.mark.parametrize("branch", ["--upload-pack=bad", "main..other", "main:other", "bad\nbranch"])
def test_project_rejects_invalid_git_branch(branch):
    with pytest.raises(ValueError):
        ProjectRequest(name="Project", gitTargetBranch=branch)


async def test_non_git_provider_supports_arguments_without_a_computer(monkeypatch):
    from mato_loop_backend.sessions import commands
    from mato_loop_backend.sessions.command_contracts import Command, CommandProvider

    command = Command("example-task", "Beispiel", "Allgemeiner Auftrag", "Perform the requested task.")
    prepare = AsyncMock(return_value={"instructions": command.instructions})
    monkeypatch.setattr(commands, "_providers", dict(commands._providers))
    commands.register_command_provider(CommandProvider("example", (command,), AsyncMock(return_value={command.name: None}), prepare))
    session = ChatSession(user_id=uuid4())
    parsed = commands.parse_command("/example-task some arguments")
    catalog = await commands.command_catalog(AsyncMock(), session)
    await commands.prepare_command(AsyncMock(), session, parsed, "/example-task some arguments")
    assert (parsed, [item["source"] for item in catalog if item["name"] == command.name], prepare.await_args.args[-1]) == (command, ["example"], "/example-task some arguments")


def test_command_registration_rejects_underscore_names():
    from mato_loop_backend.sessions.command_contracts import Command, CommandProvider
    from mato_loop_backend.sessions.commands import register_command_provider

    command = Command("example_task", "Beispiel", "Allgemeiner Auftrag", "Perform the requested task.")
    with pytest.raises(ValueError):
        register_command_provider(CommandProvider("example", (command,), AsyncMock(), AsyncMock()))


async def test_fork_is_a_host_action_not_an_agent_prompt():
    with pytest.raises(SessionServiceError, match="validation.invalid"):
        await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command("/fork"))


async def test_catalog_rejects_an_unowned_session_before_provider_discovery(monkeypatch):
    from mato_loop_backend.api.errors import ApiError
    from mato_loop_backend.api.routes import commands as routes

    monkeypatch.setattr(routes, "get_owned_session", AsyncMock(return_value=None))
    discover = AsyncMock()
    monkeypatch.setattr(routes, "command_catalog", discover)
    with pytest.raises(ApiError) as error:
        await routes.catalog(routes.CommandCatalogRequest(session_id=uuid4()), UserAccount(id=uuid4()), AsyncMock())
    assert (error.value.code, discover.await_count) == ("session.notFound", 0)


@pytest.mark.parametrize("project_fetch", [None, False, True])
async def test_command_binds_worktree_target_and_displays_its_prompt_without_runtime_instructions(monkeypatch, project_fetch):
    agent_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id, current_directory="/worktree", workspace_mode="worktree", coding_workspace={
        "mode": "worktree", "executionAgentId": str(agent_id), "repository": "/project", "path": "/worktree", "branch": "session",
        "remote": None, "targetBranch": "develop", "fetchBeforeActions": project_fetch is False, "baseCommit": "a" * 40,
    })
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/worktree", remotes=["origin"], defaultRemote="origin", defaultBranch="main", branch="session",
    )))
    db = AsyncMock()
    if project_fetch is not None:
        session.project_id = uuid4()
        db.scalar.return_value = Project(id=session.project_id, user_id=session.user_id, git_fetch_before_actions=project_fetch)
    definition = parse_command("/git-review")
    command = await prepare_command(db, session, definition, "/git-review only parser changes")
    message = Message(id=uuid4(), role="user", content="/git-review only parser changes", provider_data={"_matoloop": {"codingCommand": command}})
    result = message_dict(message)
    assert '"targetBranch": "develop"' in result["content"]
    assert command["context"]["remote"] == "origin"
    finish = await prepare_command(db, session, parse_command("/git-finish"))
    assert (finish["context"]["fetchBeforeActions"], finish["context"]["baseCommit"]) == (project_fetch is not False, "a" * 40)
    assert message.content == "/git-review only parser changes"
    assert message_payload(message)["commandPrompt"] == (
        definition.instructions + "\n\n" + REUSE_CHECKS + "\n\n" + OUTPUT_RULES
        + OUTPUT_FORMATS[definition.name] + "\n\nonly parser changes"
    )


@pytest.mark.parametrize("name", ["git-merge", "git-pr", "git-open-pr"])
@pytest.mark.parametrize("legacy_commit_flag", [False, True])
async def test_worktree_command_uses_the_current_branch_and_commits_task_changes_by_default(monkeypatch, name, legacy_commit_flag):
    agent_id = uuid4()
    remote = "origin" if name != "git-merge" else None
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id,
        current_directory="/worktree/subdirectory", workspace_mode="local", coding_workspace={
            "mode": "worktree", "executionAgentId": str(agent_id), "repository": "/project", "path": "/worktree",
            "branch": "old-name", "remote": remote, "targetBranch": "develop",
        })
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/worktree", remotes=[remote] if remote else [], defaultRemote=remote, defaultBranch="main", branch="renamed",
        worktrees=[{"path": "/project", "branch": "develop", "main": True, "locked": False},
                   {"path": "/worktree", "branch": "renamed", "main": False, "locked": False}],
    )))
    content = f"/{name}" + (" --commit" if legacy_commit_flag else "")
    command = await prepare_command(AsyncMock(), session, parse_command(content), content)
    assert (command["context"]["branch"], command["context"]["remote"], command["context"]["targetBranch"]) == ("renamed", remote, "develop")
    assert all(text in command["prompt"] for text in (
        COMMIT_INSTRUCTIONS, "Commit task changes if needed", "explicit user restrictions on commits take precedence",
        "Continue only after the session checkout is clean",
    ))
    assert command["prompt"].count(COMMIT_RULES) == command["prompt"].count(REVIEW_INSTRUCTIONS) == 1
    if name == "git-open-pr":
        prompt = command["prompt"]
        assert prompt.index(IMPLEMENT_PLAN) < prompt.index("Before the task commit") < prompt.index(COMMIT_INSTRUCTIONS)
        assert prompt.index(REVIEW_INSTRUCTIONS) < prompt.index(PUSH_PREFLIGHT_INSTRUCTIONS)
        assert "Do not update the local target or merge the PR" in prompt and LOCAL_COMPLETION not in prompt
        assert "Never push to the PR target" in prompt
    message = Message(id=uuid4(), role="user", content=content, provider_data={"_matoloop": {"codingCommand": command}})
    assert message_payload(message)["commandPrompt"] in message_dict(message)["content"]


@pytest.mark.parametrize("name", ["git-review", "git-commit", "git-push", "git-sync"])
async def test_commit_option_is_rejected_for_other_git_commands(name):
    with pytest.raises(SessionServiceError, match="validation.invalid"):
        await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command(f"/{name}"), f"/{name} --commit")


async def test_git_command_requires_the_assigned_checkout():
    session = ChatSession(id=uuid4(), workspace_mode="worktree", current_directory="/project")
    with pytest.raises(SessionServiceError, match="git.worktreeRequired"):
        await prepare_command(AsyncMock(), session, parse_command("/git-commit"))


@pytest.mark.parametrize("mode", ["local", "worktree"])
async def test_command_does_not_use_an_assigned_worktree_on_another_computer(monkeypatch, mode):
    agent_id = uuid4()
    binding = {
        "mode": mode, "executionAgentId": str(uuid4()), "repository": "/project",
        "path": "/worktree" if mode == "worktree" else "/project",
        "remote": "origin", "targetBranch": "develop",
    }
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id,
                          current_directory="/worktree", workspace_mode=mode, coding_workspace=binding)
    inspect = AsyncMock(return_value=RepositoryResult(
        repository="/worktree", remotes=["origin"], defaultRemote="origin", defaultBranch="main", branch="session",
    ))
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", inspect)
    if mode == "worktree":
        with pytest.raises(SessionServiceError, match="git.worktreeOnOtherComputer"):
            await prepare_command(AsyncMock(), session, parse_command("/git-review"))
        inspect.assert_not_awaited()
        return
    command = await prepare_command(AsyncMock(), session, parse_command("/git-review"))
    assert command["context"]["targetBranch"] == "main"
    assert session.coding_workspace == binding


async def test_publish_uses_origin_as_fallback_for_legacy_session_without_selection(monkeypatch):
    agent_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id,
                          current_directory="/project", workspace_mode="local", coding_workspace={
                              "executionAgentId": str(agent_id), "path": "/project", "remote": None,
                              "remoteIdentity": "a" * 64,
                          })
    info = RepositoryResult(
        repository="/project", remotes=["origin"], defaultRemote="origin", defaultBranch="main", branch="main",
    )
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(return_value=info))
    command = await prepare_command(AsyncMock(), session, parse_command("/git-publish"))
    assert (command["context"]["remote"], command["context"]["remoteIsFallback"]) == ("origin", True)


async def test_git_plan_stays_read_only_and_implementation_reviews_the_result():
    session = ChatSession(id=uuid4(), agent_profile_id=PLAN_PROFILE_ID)
    invocation = "/git_plan@my_bot Auswahl ohne Wartezeit"
    definition = parse_command(invocation)
    assert definition is parse_command("/git-plan")
    assert command_profile_id(definition, PLAN_PROFILE_ID) == PLAN_PROFILE_ID
    plan = await prepare_command(AsyncMock(), session, definition, invocation)
    assert plan["context"]["arguments"] == "Auswahl ohne Wartezeit"
    assert "Do not implement, run tests, create a plan file" in plan["prompt"]
    assert "detailed implementation plan directly in the chat" in plan["prompt"]
    assert "acceptance criteria and how to verify them" in plan["prompt"]
    implement = await prepare_command(AsyncMock(), session, parse_command("/git-implement"))
    assert "Review the integrated result" in implement["prompt"]
    assert "Fix required in-scope issues" in implement["prompt"]
    assert "Do not commit, merge, push or create a PR" in implement["prompt"]


async def test_workflow_check_requires_implementation_even_without_a_diff():
    command = await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command("/git-check"))
    prompt = command["prompt"]
    assert prompt.index(IMPLEMENT_PLAN) < prompt.index(REVIEW_INSTRUCTIONS)
    assert prompt.index("even with an empty diff or no task commits") < prompt.index("Implement missing parts")
    assert "Do not commit, merge, push or create a PR" in prompt


@pytest.mark.parametrize("name", ["git-complete", "git-publish"])
async def test_local_workflow_completes_prior_stages_before_any_publication(name):
    command = await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command(f"/{name}"))
    prompt = command["prompt"]
    assert prompt.index(IMPLEMENT_PLAN) < prompt.index(LOCAL_COMPLETION)
    assert prompt.index(REVIEW_INSTRUCTIONS) < prompt.index(COMMIT_INSTRUCTIONS) < prompt.index("fast-forward-only merge")
    if name == "git-publish":
        assert prompt.index(REUSE_CHECKS) < prompt.index(IMPLEMENT_PLAN)
        assert (
            prompt.index(LOCAL_COMPLETION)
            < prompt.index("Rebase all those commits onto the verified remote tip, including other integrated work.")
            < prompt.index(PUSH_PREFLIGHT_INSTRUCTIONS)
        )
        assert "Keep the session directory unchanged: do not call change_directory. Use git -C" in command["instructions"]
    else:
        assert "no push or PR" in prompt and PUSH_PREFLIGHT_INSTRUCTIONS not in prompt
    assert "Resolve clear conflicts in the task worktree without asking" in command["instructions"]
    assert command["context"]["fetchBeforeActions"] is True


@pytest.mark.parametrize("name", ["git-push", "git-pr", "git-publish", "git-publish-pr"])
async def test_every_push_path_checks_the_live_destination_and_remote_ref(name):
    command = await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command(f"/{name}"))

    assert command["instructions"].count(PUSH_PREFLIGHT_INSTRUCTIONS) == 1
    assert all(text in PUSH_PREFLIGHT_INSTRUCTIONS for text in (
        "ancestor of the selected commit", "local selection, push destination and remote ref are unchanged",
        "exactly one push URL", "non-force push of the exact verified commit via <commit>:refs/heads/<branch>",
        "remote ref again and require byte-for-byte commit equality",
    ))


async def test_git_commands_require_platform_specific_fail_fast_shell_sequences():
    command = await prepare_command(AsyncMock(), ChatSession(id=uuid4()), parse_command("/git-publish"))
    instructions = command["instructions"]
    assert all(text in instructions for text in (
        "reported platform and shell",
        "PowerShell on Windows (no POSIX syntax/utilities or assumed &&)",
        "Verify prerequisites in separate calls before dependent mutations",
        "PowerShell: $LASTEXITCODE; POSIX: fail-fast",
    ))


async def test_worktree_checks_destination_policy_before_creating_files(monkeypatch):
    from mato_loop_backend.sessions.coding import select_session_workspace

    agent_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id, session_profile={"worktrees_enabled": True})
    project = Project(id=uuid4(), user_id=session.user_id, default_execution_agent_id=agent_id,
                      default_current_directory="/project", git_remote="origin", git_target_branch="main")
    client = AsyncMock()
    monkeypatch.setattr("mato_loop_backend.sessions.coding.coding_client", AsyncMock(return_value=client))
    db = AsyncMock()
    db.scalar.return_value = None
    db.get.return_value = ExecutionAgent(home_directory="/workspace", external_filesystem_policy="deny")
    monkeypatch.setattr("mato_loop_backend.sessions.coding.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", remotes=[], defaultRemote=None, defaultBranch="main", branch="main", worktreeRoot="/data/worktrees", projectWorktreeDirectory="/data/worktrees/12345678",
    )))
    with pytest.raises(SessionServiceError, match="permission.denied"):
        await select_session_workspace(db, session, project, create=True)
    client.request.assert_not_awaited()


@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize("attached", [False, True])
@pytest.mark.parametrize("remote", [None, "upstream"])
@pytest.mark.parametrize("fetch", [True, False])
async def test_worktree_creation_binds_an_independent_identity(monkeypatch, outside, attached, remote, fetch):
    from mato_loop_backend.sessions.coding import _worktree_names, select_session_workspace

    agent_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=agent_id, session_profile={"worktrees_enabled": True})
    project = Project(id=uuid4(), user_id=session.user_id, default_execution_agent_id=agent_id, default_current_directory="/project", git_target_branch="develop", git_remote=remote,
                      git_fetch_before_actions=fetch)
    session.coding_workspace = {"executionAgentId": str(agent_id), "path": "/project", "repository": "/project", "fetchBeforeActions": not fetch}
    identity = uuid4()
    name = _worktree_names(str(identity))[1]
    assert re.fullmatch(r"[a-z]+-[a-z]+", name)
    destination = f"/data/worktrees/{str(project.id)[:8]}/{name}"
    client = AsyncMock()
    client.request.return_value = WorktreeResult(
        repository="/project", path="/outside" if outside else destination,
        branch=f"worktree-{name}" if attached else None,
        baseCommit="a" * 40, targetBranch="develop", commonDirectory="/project/.git",
        gitDirectory="/project/.git/worktrees/session",
        warningCode="git.fetchFailed" if fetch else None,
    )
    monkeypatch.setattr("mato_loop_backend.sessions.coding.coding_client", AsyncMock(return_value=client))
    monkeypatch.setattr("mato_loop_backend.sessions.coding.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None, defaultBranch="main", branch="main", worktreeRoot="/data/worktrees", projectWorktreeDirectory=f"/data/worktrees/{str(project.id)[:8]}",
    )))
    db = AsyncMock()
    db.scalar.return_value = None
    db.execute.return_value = [("/other-worktree", {}, {
        "executionAgentId": str(agent_id), "path": "/other-worktree", "commonDirectory": "/project/.git",
    }, uuid4(), "Other task", "running")]
    db.get.return_value = ExecutionAgent(home_directory="/workspace", external_filesystem_policy="auto")
    if outside:
        with pytest.raises(SessionServiceError, match="executionAgent.protocolError"):
            await select_session_workspace(db, session, project, create=True, worktree_id=identity)
        return
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", AsyncMock(return_value=(destination, "auto")))
    await select_session_workspace(db, session, project, create=True, worktree_id=identity)
    assert (session.current_directory, client.request.await_args.args[1]["sessionId"],
            client.request.await_args.args[1]["remote"], session.coding_workspace["baseCommit"],
            session.coding_workspace["warningCode"]) == (
                destination, str(identity), remote if fetch else None, "a" * 40, "git.fetchFailed" if fetch else None)


@pytest.mark.parametrize("registered", [True, False])
async def test_existing_external_worktree_is_selected_only_when_registered_without_creating_a_branch(monkeypatch, registered):
    from mato_loop_backend.sessions.coding import select_session_workspace

    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=uuid4(), session_profile={"worktrees_enabled": True})
    session.current_directory = "/project"
    project = Project(id=uuid4(), user_id=session.user_id, default_execution_agent_id=uuid4(), default_current_directory="/other")
    info = RepositoryResult(repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None,
        defaultBranch="develop", branch="develop", worktrees=[{"path": "/project", "branch": "develop", "main": True, "locked": False},
            *([{"path": "/external", "branch": "task", "main": False, "locked": False}] if registered else [])])
    monkeypatch.setattr("mato_loop_backend.sessions.coding.inspect_repository", AsyncMock(side_effect=[info, info.model_copy(update={"repository": "/external", "branch": "task"})]))
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", AsyncMock(return_value=("/external", "auto")))
    client = AsyncMock()
    monkeypatch.setattr("mato_loop_backend.sessions.coding.coding_client", AsyncMock(return_value=client))
    db = AsyncMock()
    db.scalar.return_value = None
    if not registered:
        with pytest.raises(SessionServiceError, match="git.worktreeChanged"):
            await select_session_workspace(db, session, project, "/external")
        client.request.assert_not_awaited()
        return
    await select_session_workspace(db, session, project, "/external")
    assert (session.current_directory, client.request.await_count) == ("/external", 0)


async def test_workspace_switch_grants_the_selected_working_directory(monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from mato_loop_backend.api.routes import git as routes
    from mato_loop_backend.permissions.policy import execution_directory_scope
    from mato_loop_backend.settings import AiSettings
    from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig

    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=uuid4(),
                          current_directory="/external", agent_profile_id=uuid4(), model_config_id=model.id)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    monkeypatch.setattr(routes, "workspace_session", AsyncMock(return_value=(session, Project())))
    monkeypatch.setattr(routes, "select_session_workspace", AsyncMock(return_value="ask"))
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider], models=[model])))
    await routes.switch_workspace(session.id, routes.SessionWorkspaceRequest(directory="/external"), UserAccount(id=session.user_id), db)
    grant = db.add.call_args.args[0]
    assert (grant.capability, grant.resource_scope, grant.agent_profile_id, grant.trust_level) == (
        "execution.directory", execution_directory_scope(session.preferred_execution_agent_id, "/external"), session.agent_profile_id, "public",
    )


@pytest.mark.parametrize("legacy_preview", [False, True])
async def test_repository_checks_the_actual_git_metadata_destination(monkeypatch, legacy_preview):
    validate = AsyncMock(side_effect=[("/repo", "auto"), SessionServiceError(403, "permission.denied")])
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", validate)
    client = AsyncMock()
    client.request.return_value = RepositoryResult(
        repository="/repo", commonDirectory="/outside/metadata", remotes=[],
        defaultRemote=None, defaultBranch="main", branch="main",
    )
    if legacy_preview:
        from mato_loop_backend.execution.client import ExecutionClientError

        client.request.side_effect = [
            ExecutionClientError("tool.invalidArguments", {"field": "checkRemoval", "reason": "extra_field"}),
            client.request.return_value,
        ]
    monkeypatch.setattr("mato_loop_backend.sessions.coding.coding_client", AsyncMock(return_value=client))
    with pytest.raises(SessionServiceError, match="permission.denied"):
        await inspect_repository(AsyncMock(), uuid4(), uuid4(), "/repo", check_removal=legacy_preview)
    assert validate.await_args.args[-1] == "/outside/metadata"
    assert client.request.await_count == (2 if legacy_preview else 1)


async def test_queued_followup_rejects_a_predecessor_from_another_session():
    from mato_loop_backend.sessions.message_queue import enqueue

    db = AsyncMock()
    db.get.side_effect = [None, None, Message(session_id=uuid4())]
    with pytest.raises(SessionServiceError, match="validation.invalid"):
        await enqueue(db, ChatSession(id=uuid4()), uuid4(), {"content": "Follow up"}, after_run_id=uuid4())


@pytest.mark.parametrize("changed_field", [None, "targetBranch", "remote", "remoteIsFallback"])
def test_followup_revalidates_the_git_target(changed_field):
    context = {"repository": "/worktree", "targetBranch": "main", "remote": "origin", "remoteIdentity": "a" * 64}
    fresh = {key: value for key, value in context.items() if key != "remoteIdentity"}
    if changed_field:
        fresh[changed_field] = "other"
        with pytest.raises(SessionServiceError, match="git.worktreeChanged"):
            validate_git_context(context, fresh)
    else:
        validate_git_context(context, fresh)


@pytest.mark.parametrize("source", ["codingFinish", "followup"])
def test_followup_message_shows_the_sent_prompt_and_preserves_model_provenance(source):
    from mato_loop_backend.agent.projection import command_message_content

    message = Message(id=uuid4(), role="user", content="/git-commit", provider_data={"_matoloop": {
        "source": {"type": source},
        "codingCommand": {"label": "Commit", "prompt": "Internal instructions", "instructions": "Commit task changes."},
    }})
    payload = message_payload(message)
    assert (payload["sourceType"], payload["commandPrompt"], "not a new user request" in command_message_content(message)) == (
        source, "Internal instructions", True,
    )


async def test_continuation_rejects_coding_commands_before_run_reservation(monkeypatch):
    from types import SimpleNamespace

    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.sessions.service import continue_run

    session = ChatSession(id=uuid4(), user_id=uuid4())
    db = AsyncMock()
    db.scalar.return_value = None
    monkeypatch.setattr("mato_loop_backend.sessions.archive.is_session_archived", AsyncMock(return_value=False))
    reserve = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "reserve_continuation", reserve)
    with pytest.raises(SessionServiceError, match="session.runAlreadyActive"):
        await continue_run(session.id, uuid4(), SimpleNamespace(content="/git-merge", message_id=uuid4()),
                           SimpleNamespace(id=session.user_id), db, attachments=None,
                           owned_session_query=AsyncMock(return_value=session), message_serializer=lambda value: value)
    reserve.assert_not_called()


def test_command_checkpoint_keeps_user_text_not_workflow_instructions():
    marker = "Target: origin/develop; merge review before publishing."
    message = Message(id=uuid4(), role="user", content="/git-merge", provider_data={"_matoloop": {
        "codingCommand": {"instructions": marker},
    }})
    summary = _summary_source(None, [message])
    retrieved, _ = _message_item(message, 12_000, {}, TrustLevel.PRIVATE, reference_tool_results=False)
    assert "/git-merge" in summary and marker not in summary
    assert marker in retrieved["content"]


@pytest.mark.parametrize("name", list(OUTPUT_FORMATS))
@pytest.mark.parametrize("directory", [None, "/project"])
async def test_git_commands_are_prepared_without_git_prerequisites(monkeypatch, name, directory):
    session = ChatSession(id=uuid4(), user_id=uuid4(), preferred_execution_agent_id=uuid4() if directory else None,
                          current_directory=directory, workspace_mode="local")
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository=None, remotes=[], defaultRemote=None, defaultBranch=None, branch=None,
    )))
    task = await prepare_command(AsyncMock(), session, parse_command(f"/{name}"))
    assert task["context"]["workspaceDirectory"] == directory
    assert "Read repository rules and referenced guidelines" in task["instructions"]
    assert task["instructions"].count(IMPLEMENT_PLAN) == int(
        name in {"git-implement", "git-check", "git-complete", "git-publish", "git-publish-pr"}
    )
    has_review_or_implementation = name not in {"git-plan", "git-explore", "git-init", "git-remote", "git-commit", "git-push", "git-sync"}
    assert task["instructions"].count(REUSE_CHECKS) == int(has_review_or_implementation)
    assert (COMMIT_OUTPUT in task["instructions"]) == (name not in {"git-plan", "git-explore", "git-init", "git-remote", "git-review", "git-implement", "git-check"})
    assert ((
        "Require a separate task worktree; an attached source branch must differ from the target. "
    ) in task["instructions"]) == (name in {"git-merge", "git-pr", "git-publish-pr", "git-finish", "git-complete", "git-publish"})


def test_existing_session_cannot_change_workspace_mode():
    from mato_loop_backend.api.routes.sessions import SessionUpdateRequest

    with pytest.raises(ValueError):
        SessionUpdateRequest(workspace_mode="worktree")


@pytest.mark.parametrize("url", ["https://user:secret@example.com/repo.git", "https://example.com/repo?token=secret"])
async def test_remote_flow_rejects_embedded_credentials(monkeypatch, url):
    session = ChatSession(id=uuid4(), user_id=uuid4(), current_directory="/project", workspace_mode="local")
    monkeypatch.setattr("mato_loop_backend.sessions.git_commands.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", remotes=[], defaultRemote=None, defaultBranch="main", branch="main",
    )))
    with pytest.raises(SessionServiceError, match="git.invalidRemote"):
        await prepare_command(AsyncMock(), session, parse_command("/git-remote"), f"/git-remote origin {url}")


async def test_target_selection_rejects_a_remote_that_no_longer_exists(monkeypatch):
    from mato_loop_backend.api.errors import ApiError
    from mato_loop_backend.api.routes.git import GitTargetRequest, set_target

    user = UserAccount(id=uuid4())
    session = ChatSession(id=uuid4(), user_id=user.id, current_directory="/project", workspace_mode="local")
    monkeypatch.setattr("mato_loop_backend.api.routes.git.get_owned_session", AsyncMock(return_value=session))
    monkeypatch.setattr("mato_loop_backend.sessions.archive.is_session_archived", AsyncMock(return_value=False))
    monkeypatch.setattr("mato_loop_backend.api.routes.git.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None,
        defaultBranch="main", branch="main",
    )))
    with pytest.raises(ApiError) as error:
        await set_target(session.id, GitTargetRequest(remote="origin"), user, AsyncMock())
    assert error.value.code == "git.remoteRequired"


async def test_target_adoption_does_not_change_an_unrelated_project_default(monkeypatch):
    from mato_loop_backend.api.routes.git import GitTargetRequest, set_target

    user = UserAccount(id=uuid4())
    agent_id = uuid4()
    project = Project(id=uuid4(), user_id=user.id, default_execution_agent_id=agent_id,
                      default_current_directory="/other", git_remote="upstream")
    session = ChatSession(id=uuid4(), user_id=user.id, project_id=project.id,
                          preferred_execution_agent_id=agent_id, current_directory="/project", workspace_mode="local")
    monkeypatch.setattr("mato_loop_backend.api.routes.git.get_owned_session", AsyncMock(return_value=session))
    monkeypatch.setattr("mato_loop_backend.sessions.archive.is_session_archived", AsyncMock(return_value=False))
    monkeypatch.setattr("mato_loop_backend.api.routes.git.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", commonDirectory="/project/.git", remotes=["origin"], defaultRemote="origin",
        defaultBranch="main", branch="main",
    )))
    db = AsyncMock()
    db.scalar.return_value = project
    result = await set_target(session.id, GitTargetRequest(remote="origin"), user, db)
    assert (result["projectId"], project.git_remote, session.coding_workspace["remote"]) == (None, "upstream", "origin")


async def test_target_change_cannot_replace_the_checkout_on_another_computer(monkeypatch):
    from mato_loop_backend.api.errors import ApiError
    from mato_loop_backend.api.routes.git import GitTargetRequest, set_target

    user = UserAccount(id=uuid4())
    binding = {"mode": "worktree", "executionAgentId": str(uuid4()), "path": "/assigned"}
    session = ChatSession(id=uuid4(), user_id=user.id, preferred_execution_agent_id=uuid4(),
                          current_directory="/other", coding_workspace=binding)
    monkeypatch.setattr("mato_loop_backend.api.routes.git.git_session", AsyncMock(return_value=session))
    monkeypatch.setattr("mato_loop_backend.api.routes.git.inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/other", remotes=[], defaultRemote=None, defaultBranch="main", branch="main",
    )))
    with pytest.raises(ApiError) as error:
        await set_target(session.id, GitTargetRequest(target_branch="develop"), user, AsyncMock())
    assert (error.value.code, session.coding_workspace) == ("git.worktreeChanged", binding)


async def test_worktree_warning_is_a_normal_host_message_visible_to_the_model_once():
    from unittest.mock import Mock

    from mato_loop_backend.sessions.coding import persist_worktree_warning

    session = ChatSession(id=uuid4(), coding_workspace={"mode": "worktree", "path": "/worktree",
        "executionAgentId": str(uuid4()), "baseCommit": "a" * 40, "warningCode": "git.fetchFailed"})
    db = AsyncMock()
    db.add = Mock()
    db.scalar.side_effect = [None, uuid4()]
    await persist_worktree_warning(db, session)
    await persist_worktree_warning(db, session)
    message = db.add.call_args.args[0]
    message.attachments = []
    assert (db.add.call_count, message.role, message.error_code, message_payload(message)["origin"],
            message_dict(message)["content"]) == (1, "assistant", None, "host", message.content)


@pytest.mark.parametrize("directory", ["/worktree", "/unrelated"])
@pytest.mark.parametrize("active_directory", ["/worktree/subdirectory", "/other-worktree"])
async def test_worktree_removal_protects_only_overlapping_active_runs(monkeypatch, directory, active_directory):
    from mato_loop_backend.api.errors import ApiError
    from mato_loop_backend.api.routes import git as routes
    from mato_loop_backend.sessions import coding

    user = UserAccount(id=uuid4())
    agent_id = uuid4()
    project = Project(id=uuid4(), user_id=user.id, default_execution_agent_id=uuid4(), default_current_directory="/other")
    session = ChatSession(id=uuid4(), user_id=user.id, project_id=project.id,
                          preferred_execution_agent_id=agent_id, current_directory="/project")
    affected = ChatSession(id=uuid4(), user_id=user.id, preferred_execution_agent_id=agent_id,
                           current_directory="/worktree/subdirectory", workspace_mode="worktree",
                           coding_workspace={"mode": "worktree", "path": "/worktree"})
    client = AsyncMock()
    client.request.return_value = WorktreeRemovedResult(removed=True)
    monkeypatch.setattr(routes, "workspace_session", AsyncMock(return_value=(session, project)))
    monkeypatch.setattr(routes, "inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None,
        defaultBranch="main", branch="task",
        worktrees=[{"path": "/project", "branch": "main", "main": True, "locked": False},
                   {"path": "/worktree", "branch": "task", "main": False, "locked": False}],
    )))
    monkeypatch.setattr(coding, "coding_client", AsyncMock(return_value=client))
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", AsyncMock(return_value=("/project", "auto")))
    monkeypatch.setattr("mato_loop_backend.settings.load_effective_ai", AsyncMock(return_value=AiSettings()))
    grant = AsyncMock()
    monkeypatch.setattr("mato_loop_backend.sessions.service.add_directory_grant", grant)
    db = AsyncMock()
    db.scalars.side_effect = [[active_directory], [affected]]

    if directory == "/unrelated":
        with pytest.raises(ApiError, match="git.worktreeChanged"):
            await routes.git_action(session.id, routes.GitActionRequest(action="remove", directory=directory, force=True), user, db)
        return
    if active_directory == "/worktree/subdirectory":
        with pytest.raises(ApiError, match="git.worktreeInUse"):
            await routes.git_action(session.id, routes.GitActionRequest(action="remove", directory=directory, force=True), user, db)
        client.request.assert_not_awaited()
        return
    await routes.git_action(session.id, routes.GitActionRequest(action="remove", directory=directory, force=True), user, db)

    assert client.request.await_args.args[1]["path"] == "/worktree"
    assert (session.current_directory, affected.current_directory, affected.workspace_mode,
            affected.coding_workspace["path"]) == ("/project", "/project", "local", "/project")
    grant.assert_awaited_once()


async def test_branch_management_uses_the_session_repository_after_project_defaults_change(monkeypatch):
    from mato_loop_backend.api.routes import git as routes

    user = UserAccount(id=uuid4())
    project = Project(id=uuid4(), user_id=user.id, default_execution_agent_id=uuid4(), default_current_directory="/other")
    session = ChatSession(id=uuid4(), user_id=user.id, project_id=project.id,
                          preferred_execution_agent_id=uuid4(), current_directory="/project/src")
    monkeypatch.setattr(routes, "git_session", AsyncMock(return_value=session))
    monkeypatch.setattr(routes, "inspect_repository", AsyncMock(return_value=RepositoryResult(
        repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None, defaultBranch="main", branch="main",
        worktrees=[{"path": "/project", "branch": "main", "main": True, "locked": False}],
    )))
    client, db = AsyncMock(), AsyncMock()
    db.scalar.return_value = project
    monkeypatch.setattr(routes, "coding_client", AsyncMock(return_value=client))
    await routes.git_action(session.id, routes.GitActionRequest(action="branch-create", directory="/project/src", name="task"), user, db)
    assert client.request.await_args.args[:2] == ("git.branch", {
        "path": "/project", "action": "create", "name": "task", "targetBranch": None,
    })


async def test_worktree_details_derive_sessions_from_the_current_directory_and_keep_unknown_status(monkeypatch):
    from mato_loop_backend.execution.client import ExecutionClientError
    from mato_loop_backend.sessions import coding
    from mato_loop_backend.sessions.coding import WorktreeStatusResult

    user, agent_id = UserAccount(id=uuid4()), uuid4()
    session = ChatSession(id=uuid4(), title="Shared work", user_id=user.id, preferred_execution_agent_id=agent_id,
                          current_directory="/worktree/subdirectory", coding_workspace={"path": "/other"})
    info = RepositoryResult(repository="/project", commonDirectory="/project/.git", remotes=[], defaultRemote=None, defaultBranch="main", branch="main",
        worktrees=[{"path": path, "branch": "task", "main": False, "locked": False} for path in ("/worktree", "/other")])
    client = AsyncMock()
    client.request.side_effect = [info, WorktreeStatusResult(repository="/worktree", dirty=True), ExecutionClientError("path.unavailable")]
    monkeypatch.setattr(coding, "coding_client", AsyncMock(return_value=client))
    monkeypatch.setattr("mato_loop_backend.sessions.service.validate_execution_preferences", AsyncMock(return_value=("/project", "auto")))
    db = AsyncMock()
    db.get.return_value = ExecutionAgent(home_directory="/project", home_filesystem_policy="auto", external_filesystem_policy="auto")
    db.scalars.return_value = [session]
    result = await inspect_repository(db, user.id, agent_id, "/project", worktree_details=True)
    assert [(item.dirty, [entry.id for entry in item.sessions]) for item in result.worktrees] == [(True, [session.id]), (None, [])]

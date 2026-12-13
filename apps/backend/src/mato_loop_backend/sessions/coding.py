"""Owner-bound repository discovery, worktree selection and session Git targets."""

import asyncio
import hashlib
import json
import re
from random import Random
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.execution import shell_jobs
from mato_loop_backend.execution.client import (
    ExecutionClient,
    ExecutionClientError,
    ExecutionResult,
    WorkspaceStatResult,
)
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.execution.paths import absolute_path, within
from mato_loop_backend.models import AgentRun, ChatSession, ExecutionAgent, Message, Project

_WORKTREE_ADJECTIVES = (
    "amber bold bright brisk calm clever cool cozy curious eager gentle glad happy lively "
    "lucky mellow merry misty nimble quiet rapid rosy shy silent sleepy sunny swift warm"
).split()
_WORKTREE_ANIMALS = (
    "badger bear bison bobcat cougar crane deer dolphin duck eagle falcon finch fox frog "
    "gecko hare heron ibis koala lemur lynx mole moose orca otter owl panda puffin raven "
    "robin seal sparrow stoat swan tiger turtle whale wolf wren zebra"
).split()
_WORKTREE_NAMES = [f"{adj}-{animal}" for adj in _WORKTREE_ADJECTIVES for animal in _WORKTREE_ANIMALS]


def _worktree_names(identity: str) -> list[str]:
    # Stable candidates let a repeated creation request recover its chosen destination.
    return Random(identity).sample(_WORKTREE_NAMES, 10)


def validate_git_remote(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,199}", value):
        raise ValueError("Invalid Git remote name")
    return value


def validate_git_branch(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    if (len(value) > 300 or value.startswith("-") or ".." in value or "@{" in value
            or re.search(r"[\s\x00-\x1f\x7f~^:?*\[\\]", value)
            or any(not part or part.startswith(".") or part.endswith((".", ".lock"))
                   for part in value.split("/"))):
        raise ValueError("Invalid Git branch name")
    return value


def validate_git_url(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 4096 or any(char.isspace() or ord(char) < 32 for char in value):
        raise ValueError("Invalid Git remote address")
    parsed = urlsplit(value)
    if parsed.password or parsed.query or parsed.fragment or (parsed.scheme in {"http", "https"} and parsed.username):
        raise ValueError("Credentials must be configured on the computer")
    if parsed.scheme in {"http", "https", "ssh", "git"} and parsed.hostname:
        return value
    if "://" not in value and re.fullmatch(r"(?:[^@/:\\]+@)?[^/:\\]{2,}:.+", value) and parsed.scheme != "file":
        return value
    raise ValueError("A network remote address is required")


class WorktreeSession(ExecutionResult):
    id: UUID
    title: str
    project_id: UUID | None = None


class WorktreeStatusResult(ExecutionResult):
    repository: str | None
    dirty: bool | None = None


class WorktreeEntry(ExecutionResult):
    path: str = Field(max_length=4096)
    branch: str | None = Field(max_length=300)
    main: bool
    locked: bool
    dirty: bool | None = None
    sessions: list[WorktreeSession] = Field(default_factory=list)

    _path = field_validator("path")(absolute_path)


class RepositoryResult(ExecutionResult):
    repository: str | None = Field(max_length=4096)
    common_directory: str | None = Field(default=None, max_length=4096)
    remotes: list[str] = Field(max_length=100)
    default_remote: str | None = Field(max_length=200)
    default_branch: str | None = Field(max_length=300)
    branch: str | None = Field(max_length=300)
    local_branches: list[str] = Field(default_factory=list, max_length=1000)
    local_branches_truncated: bool = False
    remote_urls: dict[str, str | None] = Field(default_factory=dict, max_length=100)
    git_directory: str | None = Field(default=None, max_length=4096)
    worktree_root: str | None = Field(default=None, max_length=4096)
    project_worktree_directory: str | None = Field(default=None, max_length=4096)
    target_has_commit: bool | None = None
    removal_checked: bool = False
    removal_error: dict | None = None
    worktrees: list[WorktreeEntry] = Field(default_factory=list, max_length=1000)

    _repository_path = field_validator("repository", "common_directory", "git_directory", "worktree_root", "project_worktree_directory")(
        lambda value: absolute_path(value) if value is not None else None
    )


class WorktreeResult(ExecutionResult):
    repository: str
    path: str
    branch: str | None
    base_commit: str = Field(pattern=r"^[0-9a-f]{40,64}$")
    target_branch: str
    common_directory: str
    git_directory: str
    warning_code: Literal["git.fetchFailed", "git.remoteDiverged", "git.remoteBranchMissing", "git.remoteRequired"] | None = None

    _paths = field_validator("repository", "path", "common_directory", "git_directory")(
        lambda value: absolute_path(value) if value is not None else None
    )


class WorktreeRemovedResult(ExecutionResult):
    removed: bool
    head_commit: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def resolve_git_target(
    session: ChatSession, project: Project | None, info: RepositoryResult,
) -> tuple[dict, str | None, str | None]:
    binding = session.coding_workspace or {}
    if (binding.get("executionAgentId") != str(session.preferred_execution_agent_id)
            or (info.repository not in {binding.get("repository"), binding.get("path")}
                and not (info.common_directory and info.common_directory == binding.get("commonDirectory")))):
        binding = {}
    configured = (project and project.default_execution_agent_id == session.preferred_execution_agent_id
                   and (project.default_current_directory == info.repository
                        or any(item.path == project.default_current_directory for item in info.worktrees)))
    return (
        binding,
        binding.get("remote") or (project.git_remote if configured else None),
        binding.get("targetBranch") or (project.git_target_branch if configured else None) or info.default_branch,
    )


def effective_git_fetch(project: Project | None) -> bool:
    configured = project.git_fetch_before_actions if project is not None else None
    return configured if configured is not None else True


async def persist_worktree_warning(db: AsyncSession, session: ChatSession) -> None:
    binding = session.coding_workspace or {}
    explanations = {
        "git.fetchFailed": "Die Remote-Aktualisierung ist fehlgeschlagen.",
        "git.remoteDiverged": "Der lokale Zielbranch und der Remote-Branch sind auseinander gelaufen.",
        "git.remoteBranchMissing": "Der Zielbranch fehlt auf dem Remote.",
        "git.remoteRequired": "Es ist kein verwendbares Remote konfiguriert.",
    }
    explanation = explanations.get(binding.get("warningCode"))
    if not explanation or binding.get("mode") != "worktree":
        return
    message_id = uuid5(session.id, f"worktree-warning:{binding.get('executionAgentId')}:{binding.get('path')}")
    if await db.scalar(select(Message.id).where(Message.id == message_id)) is not None:
        return
    db.add(Message(
        id=message_id, session_id=session.id, role="assistant",
        content=f"Hinweis zum Worktree: {explanation} Der Worktree wurde trotzdem mit dem festgelegten Basis-Commit erstellt. Der lokale Zielbranch wurde nicht verändert.",
        provider_data={"_matoloop": {"origin": "host", "worktreeWarning": {
            "code": binding["warningCode"], "path": binding["path"],
            "executionAgentId": binding["executionAgentId"], "baseCommit": binding.get("baseCommit"),
        }}},
    ))
    await db.flush()


async def coding_client(db: AsyncSession, user_id: UUID, agent_id: UUID | None) -> ExecutionClient:
    from mato_loop_backend.sessions.service import SessionServiceError

    if agent_id is None:
        raise SessionServiceError(409, "file.workspaceNotSelected")
    agent = await db.scalar(select(ExecutionAgent).where(
        ExecutionAgent.id == agent_id, ExecutionAgent.user_id == user_id,
        ExecutionAgent.revoked_at.is_(None),
    ))
    if agent is None:
        raise SessionServiceError(404, "executionAgent.notFound")
    operations = execution_agent_connections.snapshot(agent_id)
    if operations is None:
        raise SessionServiceError(409, "executionAgent.unavailable")
    return ExecutionClient(agent_id, operations)


async def inspect_repository(db, user_id, agent_id, directory, target_branch=None, *, project=None, worktree_details=False, check_removal=False) -> RepositoryResult:
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        validate_execution_preferences,
    )

    directory, _ = await validate_execution_preferences(db, user_id, agent_id, directory)
    if directory is None:
        raise SessionServiceError(409, "file.workspaceNotSelected")
    client = await coding_client(db, user_id, agent_id)
    arguments = {"path": directory, **({"targetBranch": target_branch} if target_branch else {}),
                 **({"projectId": str(project.id)} if project else {}),
                 **({"checkRemoval": True} if check_removal else {})}
    try:
        try:
            result = await client.request("git.repository", arguments, RepositoryResult)
        except ExecutionClientError as exc:
            if not (check_removal and exc.code == "tool.invalidArguments"
                    and exc.field == "checkRemoval" and (exc.params or {}).get("reason") == "extra_field"):
                raise
            arguments.pop("checkRemoval")
            result = await client.request("git.repository", arguments, RepositoryResult)
    except ExecutionClientError as exc:
        code = "git.repositoryCheckFailed" if exc.code == "tool.executionFailed" else exc.code
        raise SessionServiceError(409, code) from exc
    if result.repository is not None:
        if result.common_directory is None:
            raise SessionServiceError(502, "executionAgent.protocolError")
        await validate_execution_preferences(db, user_id, agent_id, result.common_directory)
    if result.worktrees:
        from mato_loop_backend.sessions.service import execution_filesystem_policy

        agent = await db.get(ExecutionAgent, agent_id)
        result.worktrees = [item for item in result.worktrees if execution_filesystem_policy(agent, item.path) != "deny"]
    if worktree_details and result.worktrees:
        sessions = list(await db.scalars(select(ChatSession).where(
            ChatSession.user_id == user_id, ChatSession.preferred_execution_agent_id == agent_id,
            ChatSession.current_directory.is_not(None),
            ChatSession.session_type == "chat", ChatSession.parent_session_id.is_(None),
        ).order_by(ChatSession.updated_at.desc())))
        limit = asyncio.Semaphore(4)

        async def details(item):
            item.sessions = [WorktreeSession(id=session.id, title=session.title, projectId=session.project_id)
                             for session in sessions if within(session.current_directory, item.path)]
            async with limit:
                try:
                    status = await client.request("git.changes", {"path": item.path, "statusOnly": True}, WorktreeStatusResult, timeout=10)
                    item.dirty = status.dirty if status.repository == item.path else None
                except ExecutionClientError:
                    item.dirty = None

        await asyncio.gather(*(details(item) for item in result.worktrees))
    return result


async def prepare_initial_worktree(db, session, project):
    from mato_loop_backend.sessions.service import SessionServiceError

    if project is not None and session.current_directory != project.default_current_directory:
        raise SessionServiceError(409, "git.projectWorkspaceRequired")
    return await select_session_workspace(db, session, project, create=True)


async def select_session_workspace(db, session, project, directory=None, *, create=False, worktree_id=None, restore=False):
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        execution_filesystem_policy,
        validate_execution_preferences,
    )

    agent_id = session.preferred_execution_agent_id
    recovery = (session.coding_workspace or {}).get("worktreeRecovery") if restore else None
    if restore and (not recovery or not recovery.get("commit") or not create
                    or recovery["agentId"] != str(agent_id) or session.current_directory != recovery["repository"]):
        raise SessionServiceError(409, "git.worktreeChanged")
    if project is None or project.user_id != session.user_id or (create and project.default_execution_agent_id != agent_id):
        raise SessionServiceError(409, "git.projectWorkspaceRequired")
    if await db.scalar(select(AgentRun.id).where(
        AgentRun.session_id == session.id, AgentRun.status.in_(("queued", "running", "waiting_approval", "waiting_input")),
    )):
        raise SessionServiceError(409, "session.runAlreadyActive")
    original = await inspect_repository(db, session.user_id, agent_id,
        project.default_current_directory if create else session.current_directory, **({"project": project} if create else {}))
    root = project.default_current_directory if create else next((item.path for item in original.worktrees if item.main), None)
    if not root or (create and original.repository != root):
        raise SessionServiceError(409, "git.repositoryRootRequired")
    if recovery and (root != recovery["repository"] or original.common_directory != recovery["commonDirectory"]):
        raise SessionServiceError(409, "git.worktreeChanged")
    directory = directory or root
    if (create or directory != root) and not (session.session_profile or {}).get("worktrees_enabled", False):
        raise SessionServiceError(409, "sessionTemplate.worktreesDisabled")
    previous, remote, target = resolve_git_target(session, project, original)
    if create:
        remote = remote or original.default_remote
        if not target or not original.worktree_root or not original.project_worktree_directory:
            raise SessionServiceError(409, "git.configurationRequired")
        if original.project_worktree_directory.rsplit("/", 1)[0] != original.worktree_root:
            raise SessionServiceError(502, "executionAgent.protocolError")
        identity = recovery["id"] if recovery else str(worktree_id or uuid5(session.id, "worktree"))
        paths = [f"{original.project_worktree_directory}/{name}" for name in _worktree_names(identity)]
        agent = await db.get(ExecutionAgent, agent_id)
        paths = [path for path in paths if execution_filesystem_policy(agent, path) != "deny"]
        if not paths:
            raise SessionServiceError(403, "permission.denied")
        client = await coding_client(db, session.user_id, agent_id)
        try:
            created = await client.request("git.worktree", {
                "path": root, "commonDirectory": original.common_directory,
                "ownerId": str(session.user_id), "projectId": str(project.id), "sessionId": identity,
                "targetBranch": target, "remote": remote if not recovery and effective_git_fetch(project) else None,
                "destinations": paths,
                **({"restoreCommit": recovery["commit"]} if recovery else {}),
            }, WorktreeResult, timeout=300)
        except ExecutionClientError as exc:
            if recovery and exc.code == "tool.invalidArguments" and exc.field == "restoreCommit":
                raise SessionServiceError(409, "executionAgent.updateRequired") from exc
            code = "git.worktreeFailed" if exc.code == "tool.executionFailed" else exc.code
            raise SessionServiceError(409, code) from exc
        if (created.path not in paths or created.repository != root or created.common_directory != original.common_directory
                or created.target_branch != target or created.branch not in {None, f"worktree-{created.path.rsplit('/', 1)[-1]}"}
                or (recovery and created.base_commit != recovery["commit"])):
            raise SessionServiceError(502, "executionAgent.protocolError")
        directory = created.path
        info = original
    else:
        if directory != root and not any(item.path == directory for item in original.worktrees):
            raise SessionServiceError(409, "git.worktreeChanged")
        info = original if directory == original.repository else await inspect_repository(db, session.user_id, agent_id, directory)
        if info.repository != directory or info.common_directory != original.common_directory:
            raise SessionServiceError(409, "git.worktreeChanged")
    normalized, directory_policy = await validate_execution_preferences(db, session.user_id, agent_id, directory)
    if normalized != directory:
        raise SessionServiceError(409, "git.worktreeChanged")
    session.current_directory = directory
    session.workspace_mode = "local" if directory == root else "worktree"
    session.coding_workspace = {
        "mode": session.workspace_mode, "executionAgentId": str(agent_id), "repository": root,
        "path": directory, "targetBranch": target, "remote": previous.get("remote"), "commonDirectory": info.common_directory,
        **({"baseCommit": recovery.get("baseCommit") if recovery else created.base_commit,
            "warningCode": created.warning_code} if create else {
            key: previous[key] for key in ("baseCommit", "warningCode")
            if previous.get("path") == directory and key in previous
        }),
    }
    return directory_policy


async def grant_session_workspace(db, session, policy):
    from mato_loop_backend.sessions.service import (
        add_directory_grant,
        model_for_session,
        provider_for_session,
    )
    from mato_loop_backend.settings import (
        apply_session_ai,
        effective_model_trust,
        load_effective_ai,
    )

    ai = apply_session_ai(await load_effective_ai(db, session.user_id), session)
    model = model_for_session(ai, ai.default_model_id)
    provider = provider_for_session(ai, model)
    await add_directory_grant(
        db, session.id, session.preferred_execution_agent_id, session.current_directory,
        policy, session.agent_profile_id,
        effective_model_trust(provider, model).value if provider and model else None,
    )


async def session_worktree(db, session, *, check_removal=False) -> RepositoryResult | None:
    if not session.project_id or not session.preferred_execution_agent_id or not session.current_directory:
        return None
    info = await inspect_repository(db, session.user_id, session.preferred_execution_agent_id, session.current_directory,
                                    **({"check_removal": True} if check_removal else {}))
    return info if any(item.path == info.repository and not item.main for item in info.worktrees) else None


def worktree_removal_token(session, info: RepositoryResult, affected, registered_at: float) -> str:
    return hashlib.sha256(json.dumps([
        str(session.preferred_execution_agent_id), session.current_directory, info.repository, info.common_directory,
        info.git_directory, info.branch, registered_at,
        sorted(str(item.id) for item in affected),
    ]).encode()).hexdigest()


async def sessions_in_worktree(db, user_id, agent_id, directory):
    return [item for item in await db.scalars(select(ChatSession).where(
        ChatSession.user_id == user_id,
        ChatSession.preferred_execution_agent_id == agent_id,
        ChatSession.current_directory.is_not(None),
    )) if within(item.current_directory, directory)]


async def _worktree_stat(db, session, agent_id, path) -> WorkspaceStatResult:
    from mato_loop_backend.sessions.service import SessionServiceError, execution_filesystem_policy

    client = await coding_client(db, session.user_id, agent_id)
    agent = await db.get(ExecutionAgent, agent_id)
    if agent is None:
        raise SessionServiceError(404, "executionAgent.notFound")
    if execution_filesystem_policy(agent, path) == "deny":
        raise SessionServiceError(403, "permission.denied")
    try:
        result = await client.request("filesystem.stat", {"path": path}, WorkspaceStatResult)
    except ExecutionClientError as exc:
        raise SessionServiceError(409, exc.code, params=exc.params) from exc
    if result.path != path:
        raise SessionServiceError(502, "executionAgent.protocolError")
    return result


def bound_worktree(session) -> tuple[str, str, str] | None:
    binding = session.coding_workspace or {}
    agent_id = session.preferred_execution_agent_id
    path, root, common = (binding.get(key) for key in ("path", "repository", "commonDirectory"))
    if (session.workspace_mode != "worktree" or not agent_id or not path or not root or not common
            or path == root or binding.get("executionAgentId") != str(agent_id)
            or not session.current_directory or not within(session.current_directory, path)):
        return None
    return path, root, common


async def reattach_missing_worktree(db, session) -> bool:
    """Rebind a locked session only after its recorded worktree is confirmed missing."""
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        validate_execution_preferences,
    )

    binding = bound_worktree(session)
    if binding is None:
        return False
    path, root, common = binding
    agent_id = session.preferred_execution_agent_id
    if not await _worktree_path_is_missing(db, session, agent_id, path):
        return False

    info = await inspect_repository(db, session.user_id, agent_id, root)
    if (info.repository != root or info.common_directory != common
            or not any(entry.main and entry.path == root for entry in info.worktrees)):
        raise SessionServiceError(409, "git.worktreeChanged")
    await require_worktree_idle(db, session, path)
    fallback, policy = await validate_execution_preferences(db, session.user_id, agent_id, root)
    if fallback != root:
        raise SessionServiceError(409, "git.worktreeChanged")
    # Git can recreate a worktree while the main checkout is being checked.
    if not await _worktree_path_is_missing(db, session, agent_id, path):
        raise SessionServiceError(409, "git.worktreeChanged")
    bind_main_checkout(session, root, common)
    await grant_session_workspace(db, session, policy)
    return True


async def _worktree_path_is_missing(db, session, agent_id, path) -> bool:
    from mato_loop_backend.sessions.service import SessionServiceError

    try:
        await _worktree_stat(db, session, agent_id, path)
    except SessionServiceError as exc:
        if exc.code == "file.pathNotFound":
            return True
        raise
    return False


async def scheduled_worktree_is_missing(db, session, removal) -> bool:
    return await _worktree_path_is_missing(db, session, UUID(removal["agentId"]), removal["path"])


async def worktree_registration(db, session, info: RepositoryResult) -> float:
    from mato_loop_backend.sessions.service import SessionServiceError

    if not info.git_directory:
        raise SessionServiceError(409, "git.worktreeChanged")
    # Git writes the registration file when creating or moving the worktree, not when editing its files.
    registration = await _worktree_stat(db, session, session.preferred_execution_agent_id, f"{info.git_directory}/gitdir")
    if registration.kind != "file":
        raise SessionServiceError(409, "git.worktreeChanged")
    return registration.modified_at


async def remove_session_worktree(db, session, *, impact=None, scheduled=None, recoverable=False) -> None:
    from mato_loop_backend.sessions.service import SessionServiceError

    async def remove():
        info = await session_worktree(db, session)
        if info is None:
            raise SessionServiceError(409, "git.worktreeChanged")
        if scheduled is not None and (scheduled["agentId"] != str(session.preferred_execution_agent_id)
                                      or scheduled["path"] != info.repository):
            raise SessionServiceError(409, "git.worktreeChanged")
        await remove_worktree(db, session, info, info.repository, force=True,
                              expected_impact=scheduled["impact"] if scheduled is not None else impact,
                              check_registration=scheduled is not None or recoverable, recoverable=recoverable)

    if scheduled is None:
        await remove()
        return
    if await scheduled_worktree_is_missing(db, session, scheduled):
        return
    try:
        # Discard prepared grants if the checkout disappears during removal.
        async with db.begin_nested():
            await remove()
    except SessionServiceError:
        if not await scheduled_worktree_is_missing(db, session, scheduled):
            raise


async def require_worktree_idle(db, session, directory):
    from mato_loop_backend.sessions.service import ACTIVE_RUN_STATUSES, SessionServiceError

    active_directories = await db.scalars(select(AgentRun.current_directory_snapshot).join(
        ChatSession, ChatSession.id == AgentRun.session_id,
    ).where(
        ChatSession.user_id == session.user_id,
        AgentRun.execution_agent_id == session.preferred_execution_agent_id,
        AgentRun.status.in_(ACTIVE_RUN_STATUSES),
    ))
    if (shell_jobs.uses_worktree(session.user_id, session.preferred_execution_agent_id, directory)
            or any(path and (within(path, directory) or within(directory, path)) for path in active_directories)):
        raise SessionServiceError(409, "git.worktreeInUse")


def bind_main_checkout(session, root, common_directory):
    session.coding_workspace = {**{key: value for key, value in (session.coding_workspace or {}).items()
                                  if key not in {"baseCommit", "warningCode"}}, "mode": "local",
        "executionAgentId": str(session.preferred_execution_agent_id),
        "repository": root, "path": root, "commonDirectory": common_directory}
    session.current_directory = root
    session.workspace_mode = "local"


async def remove_worktree(db, session, info: RepositoryResult, directory, *, force=False, expected_impact=None,
                          check_registration=False, recoverable=False):
    from mato_loop_backend.sessions.service import (
        SessionServiceError,
        add_directory_grant,
        model_for_session,
        provider_for_session,
        validate_execution_preferences,
    )
    from mato_loop_backend.settings import (
        apply_session_ai,
        effective_model_trust,
        load_effective_ai,
    )

    root = next((item.path for item in info.worktrees if item.main), None)
    if not root or not info.repository or not any(item.path == directory for item in info.worktrees):
        raise SessionServiceError(409, "git.worktreeChanged")
    if directory == root:
        raise SessionServiceError(409, "git.mainWorktree")
    await require_worktree_idle(db, session, directory)
    affected = await sessions_in_worktree(db, session.user_id, session.preferred_execution_agent_id, directory)
    if expected_impact is not None:
        registered_at = await worktree_registration(db, session, info)
        if worktree_removal_token(session, info, affected, registered_at) != expected_impact:
            raise SessionServiceError(409, "git.worktreeChanged")
    else:
        registered_at = None
    if affected:
        fallback, fallback_policy = await validate_execution_preferences(
            db, session.user_id, session.preferred_execution_agent_id, root,
        )
        if fallback != root:
            raise SessionServiceError(409, "git.worktreeChanged")
        ai = await load_effective_ai(db, session.user_id)
        for item in affected:
            session_ai = apply_session_ai(ai, item)
            model = model_for_session(session_ai, session_ai.default_model_id)
            provider = provider_for_session(session_ai, model)
            await add_directory_grant(
                db, item.id, item.preferred_execution_agent_id, fallback, fallback_policy,
                item.agent_profile_id, effective_model_trust(provider, model).value if provider and model else None,
            )
    client = await coding_client(db, session.user_id, session.preferred_execution_agent_id)
    try:
        removed = await client.request("git.worktree.remove", {
            "path": directory, "repository": root, "commonDirectory": info.common_directory, "force": force,
            **({"expectedRegistration": registered_at} if check_registration else {}),
        }, WorktreeRemovedResult, timeout=180)
    except ExecutionClientError as exc:
        if check_registration and exc.code == "tool.invalidArguments" and exc.field == "expectedRegistration":
            raise SessionServiceError(409, "executionAgent.updateRequired") from exc
        raise SessionServiceError(409, exc.code, params=exc.params) from exc
    previous_base = (session.coding_workspace or {}).get("baseCommit") if recoverable else None
    for item in affected:
        bind_main_checkout(item, root, info.common_directory)
    if recoverable:
        session.coding_workspace = {**(session.coding_workspace or {}), "worktreeRecovery": {
            "id": str(uuid5(session.id, f"trash-worktree:{directory}:{registered_at}")),
            "agentId": str(session.preferred_execution_agent_id), "repository": root,
            "commonDirectory": info.common_directory, "commit": removed.head_commit, "baseCommit": previous_base,
        }}

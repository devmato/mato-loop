"""Describe the assigned checkout separately from Git in the working directory."""

import json
import posixpath
import time
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from mato_loop_backend.agent.repository_instructions import repository_boundary
from mato_loop_backend.execution import ExecutionClient, ExecutionClientError, WorkspaceStatResult
from mato_loop_backend.execution.paths import is_absolute_path, within
from mato_loop_backend.models import ChatSession, ExecutionAgent
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionRequest,
    confidential_execution_path,
    execution_directory_permission,
)
from mato_loop_backend.sessions.service import execution_filesystem_policy


async def assigned_checkout(db: AsyncSession, session: ChatSession) -> dict[str, str] | None:
    binding = session.coding_workspace or {}
    path, repository = binding.get("path"), binding.get("repository")
    if not is_absolute_path(path) or not is_absolute_path(repository):
        return None
    worktree = binding.get("mode") == "worktree" or path != repository
    if not worktree and not (binding.get("commonDirectory") or binding.get("gitVerified") is True):
        # A project directory can be configured before it is known to be a Git checkout.
        return None
    try:
        agent_id = UUID(str(binding.get("executionAgentId")))
    except ValueError:
        return None
    agent = await db.get(ExecutionAgent, agent_id, populate_existing=True)
    if (not isinstance(agent, ExecutionAgent) or agent.id != agent_id or agent.user_id != session.user_id
            or agent.revoked_at is not None or execution_filesystem_policy(agent, path) == "deny"
            or confidential_execution_path(path)):
        return None
    result = {"executionAgentId": str(agent.id), "computer": agent.display_name, "checkout": path}
    if execution_filesystem_policy(agent, repository) != "deny" and not confidential_execution_path(repository):
        result["repository"] = repository
    if worktree:
        result["assignedWorktree"] = path
    for key in ("remote", "targetBranch", "baseCommit"):
        if isinstance(binding.get(key), str):
            result[key] = binding[key]
    return result


async def confirm_assigned_checkout(db: AsyncSession, session: ChatSession, agent_id: UUID, root: str) -> None:
    binding = session.coding_workspace or {}
    if (binding.get("executionAgentId") != str(agent_id)
            or binding.get("path") != root or binding.get("repository") != root
            or binding.get("commonDirectory") or binding.get("gitVerified") is True):
        return
    verified = {**binding, "gitVerified": True}
    # Do not replace a concurrent explicit reassignment or target edit.
    saved = await db.scalar(update(ChatSession).where(
        ChatSession.id == session.id, ChatSession.user_id == session.user_id,
        ChatSession.coding_workspace == binding,
    ).values(coding_workspace=verified).returning(ChatSession.id).execution_options(synchronize_session=False))
    if saved == session.id:
        set_committed_value(session, "coding_workspace", verified)
    await db.commit()


async def working_directory_repository(
    db: AsyncSession,
    client: ExecutionClient | None,
    authorize: Callable[[PermissionRequest], Awaitable[PermissionDecision]],
    cache: dict[tuple[UUID, str], tuple[list[str], str]],
) -> tuple[str | None, bool]:
    path = client.current_directory if client else None
    if not is_absolute_path(path) or not client.supports("filesystem.stat"):
        return None, False

    async def allowed(directory: str) -> bool:
        return await authorize(execution_directory_permission(
            client.agent_id, directory, capability="filesystem.read", action_kind="read",
        )) == PermissionDecision.ALLOW

    deadline = time.monotonic() + 3

    async def stat(marker: str) -> tuple[WorkspaceStatResult | None, str]:
        if not await allowed(marker):
            return None, "denied"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, "timeout"
        await db.commit()
        try:
            result = await client.request("filesystem.stat", {"path": marker}, WorkspaceStatResult, timeout=remaining)
        except ExecutionClientError as exc:
            return None, "missing" if exc.code == "file.pathNotFound" else exc.code
        return (result, "found") if result.path == marker else (None, "invalid_result")

    key = (client.agent_id, path)
    if not await allowed(path):
        return None, False
    if key not in cache:
        # Retain only the current workspace observation. Never follow a .git file into shared metadata.
        cache.clear()
        cache[key] = await repository_boundary(path, stat)
    else:
        ancestors, status = cache[key]
        if status in {"found", "not_found"}:
            for directory in ancestors:
                if not await allowed(posixpath.join(directory, ".git")):
                    return None, False
    ancestors, status = cache[key]
    if status == "found" and await allowed(ancestors[-1]):
        return ancestors[-1], True
    return None, status == "not_found"


def git_runtime_prompt(
    assigned: dict[str, str] | None, active_root: str | None,
    *, selected_id: UUID | None, connected: bool, current_directory: str | None,
    active_checked: bool,
) -> str | None:
    if assigned is None and not active_root:
        return "The current working directory is outside a Git repository." if active_checked else None
    payload: dict[str, object] = {"assignedCheckout": assigned}
    if assigned is not None:
        same_computer = assigned["executionAgentId"] == str(selected_id)
        payload["assignmentStatus"] = (
            "otherComputer" if not same_computer else "computerOffline" if not connected else "onSelectedComputer"
        )
        payload["currentDirectoryInAssignedCheckout"] = bool(
            same_computer and is_absolute_path(current_directory) and within(current_directory, assigned["checkout"])
        )
    payload["workingDirectoryGit"] = (
        {"repository": active_root} if active_root else "notInRepository" if active_checked else "unverified"
    )
    return "Git workspace context:\n" + json.dumps(payload, ensure_ascii=False, sort_keys=True)

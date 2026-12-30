from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from typing import BinaryIO
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.file_content import bound_tree
from mato_loop_backend.execution import (
    ExecutionAgentError,
    ExecutionClientError,
    execution_agent_connections,
)
from mato_loop_backend.execution.paths import absolute_path, parts, windows_path
from mato_loop_backend.execution.provisioning import ensure_awake, owned_computer
from mato_loop_backend.files.adapters import StorageAdapter
from mato_loop_backend.files.service import FileRoot, RootFileError, RootFileService
from mato_loop_backend.files.vfs import VFS
from mato_loop_backend.models import (
    ChatSession,
    PermissionGrant,
    UserAccount,
)
from mato_loop_backend.permissions.policy import _vfs_path_scope
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session
from mato_loop_backend.sessions.state import deleted_session_clause, project_session_clause
from mato_loop_backend.settings import InstanceLimits, SettingsStore

logger = logging.getLogger(__name__)


class FileScope(StrEnum):
    FILESYSTEM = "filesystem"
    SESSION = "session"
    VFS = "vfs"


@dataclass(slots=True)
class _FileContext:
    root_files: RootFileService | None = None
    root: FileRoot | None = None
    current_directory: str | None = None
    agent_id: UUID | None = None
    agent_writable: bool = True
    agent_operations: frozenset[str] = frozenset()
    instance_limits: InstanceLimits = field(default_factory=InstanceLimits)
    tree: VFS | None = None

    def normalize_path(self, path: str) -> str:
        if self.agent_id is not None:
            return _normalize_agent_path(path)
        if self.root_files is not None:
            return self.root_files.normalize_relative_path(path)
        if self.tree is None or not path.startswith("/"):
            raise ApiError(400, "file.invalidPath")
        return path


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_AGENT_ERROR_CODES = {
    "file.changed": (409, "file.changed"),
    "file.invalidEncoding": (400, "file.invalidEncoding"),
    "file.readOnlyFilesystem": (403, "file.readOnlyFilesystem"),
    "file.renameUnavailable": (409, "file.renameUnavailable"),
    "file.storageFull": (507, "file.storageFull"),
    "file.tooLarge": (413, "file.tooLarge"),
    "git.localBranchRequired": (409, "git.localBranchRequired"),
    "git.reviewBaseMissing": (409, "git.reviewBaseMissing"),
    "operation.tooLarge": (413, "file.operationTooLarge"),
    "path.exists": (409, "file.pathAlreadyExists"),
    "path.accessDenied": (403, "file.accessDenied"),
    "path.invalid": (400, "file.invalidPath"),
    "path.invalidDestination": (400, "file.invalidDestination"),
    "path.notDirectory": (404, "file.directoryNotFound"),
    "path.notEmpty": (409, "file.directoryNotEmpty"),
    "path.notFile": (400, "file.notAFile"),
    "path.notFound": (404, "file.pathNotFound"),
    "path.unavailable": (500, "file.unavailable"),
    "path.rootMutation": (400, "file.rootMutationForbidden"),
    "path.symlinkUnsupported": (400, "file.symlinkForbidden"),
    "path.unsupportedType": (400, "file.unsupportedType"),
    "root.stale": (503, "executionAgent.unavailable"),
    "root.unavailable": (503, "executionAgent.unavailable"),
    "root.unknown": (503, "executionAgent.unavailable"),
}
_MANAGER_ERROR_CODES = {
    "executionAgent.operationUnavailable",
    "executionAgent.outcomeUnknown",
    "executionAgent.protocolError",
    "executionAgent.replaced",
    "executionAgent.requestTooLarge",
    "executionAgent.responseTooLarge",
    "executionAgent.revoked",
    "executionAgent.timeout",
    "executionAgent.unavailable",
}


def _normalize_agent_path(path: str) -> str:
    try:
        return absolute_path(path)
    except ValueError as exc:
        raise ApiError(400, "file.invalidPath") from exc


async def _agent_context(
    db: AsyncSession,
    user: UserAccount,
    agent_id: UUID,
    *,
    instance_limits: InstanceLimits,
    current_directory: str | None = None,
    writable: bool = True,
    wake: bool = True,
    lock_session: ChatSession | None = None,
) -> _FileContext:
    binding = (lock_session.preferred_execution_agent_id, lock_session.current_directory) if lock_session else None
    owned = await owned_computer(db, user.id, agent_id)
    if owned is None:
        raise ApiError(404, "executionAgent.notFound")
    if wake and not await ensure_awake(db, owned):
        raise ApiError(503, "executionAgent.unavailable")
    if lock_session is not None:
        # A cold start must not hold the session lock or outlive a workspace switch.
        locked = await _write_session(db, lock_session.id, user, lock=True)
        if binding != (locked.preferred_execution_agent_id, locked.current_directory):
            raise ApiError(409, "file.changed")
    snapshot = execution_agent_connections.snapshot(agent_id)
    if snapshot is None:
        raise ApiError(503, "executionAgent.unavailable")
    return _FileContext(
        root=FileRoot.WORKSPACE,
        current_directory=current_directory,
        agent_id=agent_id,
        agent_writable=writable,
        agent_operations=snapshot,
        instance_limits=instance_limits,
    )


async def _write_session(db: AsyncSession, session_id: UUID, user: UserAccount, *, lock: bool) -> ChatSession:
    try:
        session = await get_owned_session(db, session_id, user.id, for_update=lock)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code) from exc
    if session is None or session.user_id != user.id:
        raise ApiError(404, "session.notFound")
    return session


async def _file_context(
    scope: FileScope,
    session_id: UUID | None,
    user: UserAccount,
    db: AsyncSession,
    *,
    current_directory: str | None = None,
    root_identity: str | None = None,
    execution_agent_id: UUID | None = None,
    for_update: bool = False,
    wake: bool = True,
    instance_limits: InstanceLimits | None = None,
) -> _FileContext:
    if scope is FileScope.VFS:
        if not root_identity or any(value is not None for value in (
            session_id, current_directory, execution_agent_id,
        )):
            raise ApiError(400, "file.invalidRoot")
        tree = await bound_tree(db, user.id, root_identity)
        return _FileContext(tree=tree, instance_limits=tree.limits)
    instance_limits = instance_limits or await SettingsStore.load(db, InstanceLimits)
    session = None
    if session_id is not None:
        if for_update:
            session = await _write_session(db, session_id, user, lock=scope is FileScope.SESSION or not wake)
        else:
            session = await db.scalar(select(ChatSession).where(
                ChatSession.id == session_id, ChatSession.user_id == user.id, ~deleted_session_clause(),
                project_session_clause(),
            ))
            if session is None or session.user_id != user.id:
                raise ApiError(404, "session.notFound")
    if scope is FileScope.SESSION:
        if session is None:
            raise ApiError(400, "file.sessionRequired")
        root = await _session_root(db, user, session, root_identity, for_update=for_update)
        return _session_context(root, instance_limits)
    if root_identity is not None:
        raise ApiError(400, "file.invalidRoot")
    agent_id = execution_agent_id
    if agent_id is None and session is not None:
        agent_id = session.preferred_execution_agent_id
        current_directory = current_directory or session.current_directory
    if agent_id is None:
        raise ApiError(400, "file.workspaceNotSelected")
    return await _agent_context(
        db, user, agent_id, instance_limits=instance_limits, current_directory=current_directory, wake=wake,
        lock_session=session if for_update and wake else None,
    )


async def _session_root(
    db: AsyncSession, user: UserAccount, session: ChatSession, root_identity: str | None, *, for_update: bool,
) -> ChatSession:
    if root_identity is None or root_identity == str(session.id):
        return session
    try:
        root_id = UUID(root_identity)
    except (TypeError, ValueError) as exc:
        raise ApiError(404, "file.fileNotFound") from exc
    if str(root_id) != root_identity:
        raise ApiError(404, "file.fileNotFound")
    # Only the authenticated owner's explorer may cross project boundaries.
    # Model tools use the stricter files.access.project_read_files scope.
    statement = select(ChatSession).where(
        ChatSession.id == root_id, ~deleted_session_clause(), ChatSession.user_id == user.id,
        project_session_clause(),
        ChatSession.parent_session_id.is_(None), ChatSession.session_type == "chat",
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    root = await db.scalar(statement)
    if root is None or root.id != root_id or root.user_id != user.id:
        raise ApiError(404, "file.fileNotFound")
    return root


def _session_context(root: ChatSession, limits: InstanceLimits) -> _FileContext:
    return _FileContext(
        root_files=RootFileService(
            root.id, project_id=root.project_id, user_id=root.user_id,
            user_quota_bytes=limits.user_quota_bytes, max_editable_text_bytes=limits.max_editable_text_bytes,
        ),
        root=FileRoot.SESSION,
        instance_limits=limits,
    )


def _context_error(exc: RootFileError | ExecutionClientError) -> ApiError:
    if isinstance(exc, ExecutionClientError) and exc.code not in {
        "file.invalidPath", "file.rootMutationForbidden", "file.invalidEncoding", "file.notAFile",
    }:
        return _execution_error(exc.code, manager=exc.code == "executionAgent.unavailable")
    if exc.code in {"file.changed", "file.pathAlreadyExists"}:
        return ApiError(409, exc.code)
    if exc.code in {
        "file.directoryNotFound",
        "file.fileNotFound",
        "file.pathNotFound",
        "file.revisionNotFound",
    }:
        return ApiError(404, exc.code)
    if exc.code in {
        "file.operationTooLarge",
        "file.tooLarge",
    }:
        return ApiError(413, exc.code)
    if exc.code == "file.userQuotaExceeded":
        return ApiError(507, exc.code)
    return ApiError(400, exc.code)


def _join_path(parent: str, name: str) -> str:
    return name if parent == "." else f"{parent.rstrip('/')}/{name}"


def _copy_paths(path: str, directory: bool) -> Iterator[str]:
    yield path
    parent, separator, name = path.rpartition("/")
    dot = name.rfind(".") if not directory else -1
    split = dot if dot > 0 else len(name)
    stem = re.sub(r" - Kopie(?: \([0-9]+\))?$", "", name[:split])
    for number in range(1, 1001):
        suffix = "" if number == 1 else f" ({number})"
        candidate = f"{parent}{separator}{stem} - Kopie{suffix}{name[split:]}"
        if candidate != path:
            yield candidate


async def _write_destination[T](
    storage: StorageAdapter, path: str, write: Callable[[str], Awaitable[T]], *,
    rename: bool, directory: bool = False, occupied: set[str] | None = None,
) -> tuple[str, T]:
    """Use hints to avoid unnecessary transfers; the exclusive write decides any race."""
    if not rename:
        return path, await write(path)
    if path == "." or path.endswith("/"):
        raise ApiError(400, "file.rootMutationForbidden")
    for candidate in _copy_paths(path, directory):
        if len(candidate) > 4096:
            raise ApiError(400, "file.invalidPath")
        if occupied is None:
            try:
                await storage.stat(candidate)
            except (RootFileError, ExecutionClientError, ApiError) as exc:
                if exc.code != "file.pathNotFound":
                    raise
            else:
                continue
        else:
            key = candidate.casefold() if windows_path(candidate) else candidate
            if key in occupied:
                continue
        try:
            result = await write(candidate)
        except (RootFileError, ExecutionClientError, ApiError) as exc:
            if exc.code != "file.pathAlreadyExists":
                raise
            continue
        if occupied is not None:
            occupied.add(key)
        return candidate, result
    raise ApiError(409, "file.pathAlreadyExists")


def _is_same_or_descendant(path: str, parent: str) -> bool:
    if not path.startswith(("/",)) and not re.match(r"^[A-Z]:/", path):
        path_parts = PurePosixPath(path).parts
        parent_parts = PurePosixPath(parent).parts
    else:
        path_parts = parts(path)
        parent_parts = parts(parent)
    if re.match(r"^[A-Z]:/", path):
        path_parts = tuple(part.casefold() for part in path_parts)
        parent_parts = tuple(part.casefold() for part in parent_parts)
    return path_parts[: len(parent_parts)] == parent_parts


async def _clear_context_grants(
    db: AsyncSession,
    user: UserAccount,
    context: _FileContext,
    affected_paths: tuple[str, ...],
) -> None:
    root_name = context.root.value if context.root is not None else None
    root_identity = None
    if context.root_files is not None and context.root is not None:
        root_identity = context.root_files.root_identity(context.root)
    resource_types = ("vfs_path",) if context.tree is not None else (
        "execution_directory", "root_path", "execution_path", "session_path", "administrator_path",
    )
    grants = await db.scalars(
        select(PermissionGrant)
        .join(ChatSession, ChatSession.id == PermissionGrant.session_id)
        .where(ChatSession.user_id == user.id, PermissionGrant.resource_type.in_(resource_types))
    )
    for grant in grants.all():
        remove = False
        if context.tree is not None:
            vfs_scope = _vfs_path_scope(grant.resource_scope)
            remove = vfs_scope is None or (vfs_scope[1] == context.tree.binding and any(
                vfs_scope[2] == path or vfs_scope[2].startswith(path + "/") for path in affected_paths
            ))
        elif grant.resource_type in {"execution_directory", "execution_path", "administrator_path"}:
            if context.agent_id is None:
                continue
            try:
                scope = json.loads(grant.resource_scope)
                grant_path = scope["path"]
                remove = (
                    scope["agentId"] == str(context.agent_id)
                    and isinstance(grant_path, str)
                    and any(
                        _is_same_or_descendant(grant_path, path)
                        for path in affected_paths
                    )
                )
            except (KeyError, TypeError, json.JSONDecodeError):
                remove = True
        elif grant.resource_type in {"root_path", "session_path"}:
            try:
                scope = json.loads(grant.resource_scope)
                grant_path = scope["path"]
                remove = (
                    scope["root"] == root_name
                    and scope["identity"] == root_identity
                    and isinstance(grant_path, str)
                    and any(
                        _is_same_or_descendant(grant_path, path)
                        for path in affected_paths
                    )
                )
            except (KeyError, TypeError, json.JSONDecodeError):
                remove = True
        if remove:
            await db.delete(grant)


async def _prepare_mutation(
    db: AsyncSession, user: UserAccount, context: _FileContext, *paths: str,
) -> None:
    tree = context.tree
    if tree is not None:
        targets = [await tree.resolve(path) for path in paths]
        for target in targets:
            tree._personal(target)
    await _clear_context_grants(db, user, context, paths)
    await db.commit()
    if tree is not None:
        for target in targets:
            await tree.recheck(target)


def _require_agent_operations(context: _FileContext, *operations: str) -> None:
    if context.agent_id is not None and not set(operations) <= context.agent_operations:
        raise ApiError(503, "executionAgent.operationUnavailable")


def _stream_file(handle: BinaryIO) -> Iterator[bytes]:
    with handle:
        while chunk := handle.read(1024 * 1024):
            yield chunk


def _execution_error(code: str, *, manager: bool = False) -> ApiError:
    if code in _AGENT_ERROR_CODES:
        status_code, safe_code = _AGENT_ERROR_CODES[code]
        return ApiError(status_code, safe_code)
    if manager and code in _MANAGER_ERROR_CODES:
        return ApiError(503, code)
    return ApiError(502, "executionAgent.protocolError")


async def _agent_request(
    context: _FileContext, operation: str, arguments: dict, *, timeout: float | None = None
) -> dict:
    if (
        context.agent_id is None
    ):
        raise ApiError(500, "internal.unexpected")
    if not context.agent_writable and operation in {
        "filesystem.copy",
        "filesystem.delete",
        "filesystem.import",
        "filesystem.mkdir",
        "filesystem.move",
        "filesystem.rename",
        "filesystem.write",
    }:
        raise ApiError(403, "http.forbidden")
    try:
        request_kwargs = {"timeout": timeout} if timeout is not None else {}
        response = await execution_agent_connections.request(
            context.agent_id, operation, arguments, **request_kwargs
        )
    except ExecutionAgentError as exc:
        raise _execution_error(exc.code, manager=True) from exc
    if not response.ok:
        error_code = response.error.code if response.error else ""
        logger.warning("MatoLoop Agent operation %s failed: %s", operation, error_code)
        raise _execution_error(error_code)
    if not isinstance(response.result, dict):
        raise ApiError(502, "executionAgent.protocolError")
    return response.result

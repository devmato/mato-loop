from __future__ import annotations

import asyncio
import os
import posixpath
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, BinaryIO, Literal
from uuid import UUID

from anyio import CancelScope
from sqlalchemy import or_, select

import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.execution import (
    ExecutionClient,
    ExecutionClientError,
    WorkspaceDeleteResult,
    WorkspaceGlobResult,
    WorkspaceGrepCounts,
    WorkspaceGrepResult,
    WorkspaceListResult,
    WorkspacePatchResult,
    WorkspacePathResult,
    WorkspaceReadResult,
    WorkspaceStatResult,
    WorkspaceWriteResult,
)
from mato_loop_backend.execution.paths import absolute_path
from mato_loop_backend.files.archives import MAX_EXPORT_BYTES
from mato_loop_backend.files.service import (
    FileRevision,
    FileRoot,
    RootFileError,
    RootFileService,
    WorkingFileRevision,
)
from mato_loop_backend.models import AgentRun, ChatSession, Message
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    PermissionRequest,
    execution_directory_permission,
    path_permission,
    project_session_path_permission,
    vfs_path_permission,
)
from mato_loop_backend.sessions.state import deleted_session_clause, project_session_clause
from mato_loop_backend.tools.arguments import SessionFileReadArguments
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolFileAction as ToolFileAction

if TYPE_CHECKING:
    from mato_loop_backend.files.vfs import VFS, Target


def delegated_session_files(context: ToolContext, *roots: str) -> bool:
    return context.session.parent_session_id is not None and "session" in roots


async def create_output_stream(
    output_files: RootFileService, filename: str, source: BinaryIO
) -> FileRevision | WorkingFileRevision:
    pending = asyncio.create_task(
        asyncio.to_thread(
            output_files.create_output_stream,
            filename,
            source,
            max_bytes=MAX_EXPORT_BYTES,
        )
    )
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        async def finish_and_discard() -> None:
            result = (await asyncio.gather(pending, return_exceptions=True))[0]
            if isinstance(result, WorkingFileRevision) and result.run_id == output_files.run_id:
                await asyncio.to_thread(output_files.discard_run_output, result.file_id)

        cleanup = asyncio.create_task(finish_and_discard())
        while not cleanup.done():
            try:
                with CancelScope(shield=True):
                    await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()
        raise


def execution_path(context: ToolContext, path: str) -> str:
    client = workspace_client(context)
    if not path or "\\" in path or any(
        ord(character) < 32 or 127 <= ord(character) <= 159 for character in path
    ):
        raise ExecutionClientError("file.invalidPath")
    if path.startswith("/") or re.match(r"^[A-Z]:/", path):
        resolved = posixpath.normpath(path)
    elif client.current_directory is not None:
        resolved = posixpath.normpath(posixpath.join(client.current_directory, path))
    else:
        raise ExecutionClientError("file.workspaceNotSelected")
    if re.fullmatch(r"[A-Z]:", resolved):
        resolved += "/"
    try:
        absolute_path(resolved)
    except ValueError as exc:
        raise ExecutionClientError("file.invalidPath") from exc
    return resolved


def file_path(
    context: ToolContext, root: FileRoot | str, path: str,
    *, root_files: RootFileService | None = None,
) -> str:
    return (
        execution_path(context, path)
        if FileRoot(root) is FileRoot.WORKSPACE
        else (root_files or context.root_files).normalize_relative_path(path)
    )


@dataclass(frozen=True, slots=True)
class BoundInput:
    """Keep the source selected before an approval, never resolve the name again at another root."""

    root: str
    path: str
    request: PermissionRequest
    tree: VFS | None = None
    target: Target | None = None

    @property
    def personal(self) -> bool:
        return self.target is not None and self.target.kind == "personal"

    async def recheck(self, context: ToolContext, *, check_dirty: bool = False) -> None:
        if self.tree is not None:
            if self.personal and self.tree.integration_id:
                if not await self.tree.authorize_drive(context, self.target, write=False):
                    raise RootFileError("permission.denied", "Drive access denied")
                if await context.ask_handler(self.request, check_only=True) not in {PermissionDecision.ALLOW, PermissionDecision.ASK}:
                    raise RootFileError("permission.denied", "File access changed")
            await self.tree.recheck(self.target)
        if check_dirty:
            if self.personal:
                await self.tree.protect_editor(self.target)
            elif await active_file_is_dirty(context, self.root, self.path):
                raise RootFileError("file.activeDirty", "File has unsaved changes")

    async def read(self, context: ToolContext, *, limit: int, check_dirty: bool = False) -> bytes:
        await self.recheck(context, check_dirty=check_dirty)
        if self.personal:
            return await self.tree.read(self.path, limit)
        return await read_bytes(context, self.root, self.path, limit=limit)


def uses_directory(context: ToolContext, path: str) -> bool:
    return path.startswith("/") or bool(getattr(context.session, "files_directory", None))


async def bind_input(
    context: ToolContext, root: str, path: str, *, action_kind: str, action_label: str,
    capability: str = "filesystem.read",
) -> BoundInput:
    if delegated_session_files(context, root):
        raise RootFileError("permission.denied", "Delegation does not grant file access")
    tree = target = None
    if root == "session" and uses_directory(context, path):
        from mato_loop_backend.files.vfs import VFS

        tree = await VFS.for_tools(context)
        target = await tree.resolve(path)
        if target.kind == "virtual" or (target.kind == "session" and target.session_id != context.session.id):
            raise RootFileError("permission.denied", "Expected a personal or current-session file")
        normalized = target.path if target.kind == "personal" else target.relative
    else:
        normalized = file_path(context, root, path)
    if target is not None and target.kind == "personal":
        request = vfs_path_permission(context.session.user_id, target.binding, normalized,
                                      capability="filesystem.read", action_kind=action_kind, label=action_label)
    else:
        request = filesystem_permission(context, root=root, path=normalized, capability=capability,
                                        action_kind=action_kind, action_label=action_label)
    source = BoundInput(root, normalized, request, tree, target)
    context.bound_options.setdefault("file_inputs", {})[root, path] = source
    return source


def bound_input(context: ToolContext, root: str, path: str) -> BoundInput:
    source = context.bound_options.get("file_inputs", {}).get((root, path))
    if source is None:
        raise RootFileError("permission.denied", "File was not bound before approval")
    return source


async def read_bytes(
    context: ToolContext, root: FileRoot | str, path: str,
    *, limit: int, root_files: RootFileService | None = None,
) -> bytes:
    """Read an authorized file, exporting computer bytes only on demand."""
    normalized = file_path(context, root, path, root_files=root_files)
    if FileRoot(root) is FileRoot.WORKSPACE:
        client = workspace_client(context)
        await context.db.commit()
        data = await client.read_bytes(normalized, limit=limit)
    else:
        data = await asyncio.to_thread(
            (root_files or context.root_files).read_bytes, root, normalized, limit=limit,
        )
    if len(data) > limit:
        raise RootFileError("file.tooLarge", "File exceeds the read limit")
    return data


def filesystem_permission(
    context: ToolContext,
    *,
    root: FileRoot | str,
    path: str,
    capability: str,
    action_kind: str,
    action_label: str,
    root_files: RootFileService | None = None,
    target_session_id: UUID | None = None,
) -> PermissionRequest:
    if FileRoot(root) is FileRoot.WORKSPACE:
        client = workspace_client(context)
        absolute_path = execution_path(context, path)
        return execution_directory_permission(
            client.agent_id,
            absolute_path,
            capability=capability,
            action_kind=action_kind,
            title=f"{action_label} erlauben?",
            summary=f"Der Agent möchte {absolute_path} verwenden.",
        )
    selected_files = root_files or context.root_files
    if target_session_id is not None and target_session_id != context.session.id:
        assert context.session.project_id is not None
        return project_session_path_permission(
            project_id=context.session.project_id,
            session_id=target_session_id,
            relative_path=path,
            action_kind=action_kind,
            action_label=action_label,
            capability=capability,
        )
    return path_permission(
        root_files=selected_files,
        root=root,
        capability=capability,
        relative_path=path,
        action_kind=action_kind,
        action_label=action_label,
    )


def workspace_client(context: ToolContext) -> ExecutionClient:
    if context.execution_client is None:
        raise ExecutionClientError("file.workspaceNotSelected")
    return context.execution_client


async def active_file_is_dirty(
    context: ToolContext, root: FileRoot | str, path: str
) -> bool:
    message = await context.db.scalar(
        select(Message)
        .join(AgentRun, AgentRun.input_message_id == Message.id)
        .where(AgentRun.id == context.run_id)
    )
    runtime_data = (
        message.provider_data.get("_matoloop")
        if message is not None and isinstance(message.provider_data, dict)
        else None
    )
    active = runtime_data.get("activeFile") if isinstance(runtime_data, dict) else None
    if not isinstance(active, dict) or active.get("dirty") is not True:
        return False
    selected_root = FileRoot(root)
    return (
        active.get("root") == selected_root.value
        and (
            active.get("executionAgentId") == str(workspace_client(context).agent_id)
            if selected_root is FileRoot.WORKSPACE
            else active.get("rootIdentity") == context.root_files.root_identity(selected_root)
        )
        and active.get("path") == path
    )


async def directory_allowed(
    context: ToolContext,
    path: str,
    *,
    ask: bool,
    changes_directory: bool = False,
) -> bool:
    request = execution_directory_permission(
        workspace_client(context).agent_id,
        path,
        action_kind=("change_directory" if changes_directory else "use_directory"),
    )
    return await tools_access.allow(context, request) if ask else await PermissionPolicy.evaluate(
        context.db, context.session, request, context.root_files
    ) == PermissionDecision.ALLOW


def require_workspace_path(actual: str, expected: str) -> None:
    if actual != expected:
        raise ExecutionClientError("executionAgent.protocolError")


async def workspace_request(
    context: ToolContext,
    operation: str,
    arguments: dict[str, Any],
    result_model: type[WorkspaceDeleteResult]
    | type[WorkspaceGlobResult]
    | type[WorkspaceGrepCounts]
    | type[WorkspaceGrepResult]
    | type[WorkspaceListResult]
    | type[WorkspacePatchResult]
    | type[WorkspacePathResult]
    | type[WorkspaceReadResult]
    | type[WorkspaceStatResult]
    | type[WorkspaceWriteResult],
    *,
    timeout: float | None = None,
) -> Any:
    client = workspace_client(context)
    # End local DB work before waiting on the Agent.
    await context.db.commit()
    return await client.request(operation, arguments, result_model, timeout=timeout)


async def project_read_files(
    arguments: SessionFileReadArguments,
    context: ToolContext,
) -> tuple[RootFileService, UUID] | None:
    target_id = arguments.session_id or context.session.id
    if arguments.root == "workspace" or target_id == context.session.id:
        return context.root_files, context.session.id
    if context.session.project_id is None:
        return None
    target = await context.db.scalar(
        select(ChatSession).where(
            ChatSession.id == target_id,
            ~deleted_session_clause(),
            project_session_clause(),
            ChatSession.user_id == context.session.user_id,
            ChatSession.project_id == context.session.project_id,
            ChatSession.session_type == "chat",
            or_(ChatSession.parent_session_id.is_(None), ChatSession.parent_session_id == context.session.id),
        )
    )
    if target is None:
        return None
    return (
        RootFileService(
            target.id,
            project_id=target.project_id,
            run_id=context.root_files.run_id,
            session_storage=context.root_files.session_storage,
            user_id=context.root_files.user_id,
            user_quota_bytes=context.root_files.user_quota_bytes,
            max_editable_text_bytes=context.root_files.max_editable_text_bytes,
        ),
        target.id,
    )


def regular_file_action(
    context: ToolContext,
    operation: Literal["write", "create", "edit", "delete", "mkdir", "copy", "move"],
    root: Literal["session", "workspace"],
    path: str,
    *,
    source_path: str | None = None,
    source_root: Literal["session", "workspace"] | None = None,
) -> tuple[ToolFileAction, ...]:
    path = (
        execution_path(context, path)
        if root == "workspace"
        else context.root_files.normalize_relative_path(path)
    )
    kind = "path" if operation == "delete" else context.root_files.path_kind(root, path)
    size = None
    if kind == "file":
        with context.root_files.open_file(root, path) as handle:
            size = os.fstat(handle.fileno()).st_size
    return (
        ToolFileAction(
            operation=operation,
            root=root,
            root_identity=context.root_files.root_identity(root),
            path=path,
            filename=path.rsplit("/", 1)[-1],
            size_bytes=size,
            kind=kind,
            source_path=source_path,
            source_root=source_root,
        ),
    )

def workspace_file_action(
    context: ToolContext,
    operation: Literal["write", "create", "edit", "delete", "mkdir", "copy", "move"],
    path: str,
    size: int | None = None,
    *,
    kind: Literal["file", "directory", "path"] = "file",
    source_path: str | None = None,
    source_root: Literal["session", "workspace"] | None = None,
) -> tuple[ToolFileAction, ...]:
    client = workspace_client(context)
    return (
        ToolFileAction(
            operation=operation,
            root="workspace",
            root_identity=None,
            path=path,
            filename=path.rsplit("/", 1)[-1],
            size_bytes=size,
            execution_agent_id=str(client.agent_id),
            current_directory=client.current_directory,
            kind=kind,
            source_path=source_path,
            source_root=source_root,
        ),
    )

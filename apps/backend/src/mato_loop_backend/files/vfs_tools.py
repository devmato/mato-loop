"""Bind tool paths before approvals; keep session storage behind its existing handlers."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
from pathlib import PurePosixPath

from mato_loop_backend.files import access
from mato_loop_backend.files.adapters import StorageAdapter
from mato_loop_backend.files.search import GREP_TIMEOUT_SECONDS, MAX_SEARCH_RESULTS, GrepResults
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.files.vfs import VFS, Target
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    confidential_execution_path,
    vfs_path_permission,
)
from mato_loop_backend.tools.access import allow
from mato_loop_backend.tools.arguments import (
    CopyPathArguments,
    CreateDirectoryArguments,
    DeletePathArguments,
    EditFileArguments,
    GlobArguments,
    GrepArguments,
    MovePathArguments,
    ProvideFileArguments,
    ReadArguments,
    SessionFileReadArguments,
    WriteFileArguments,
)
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolFileAction, ToolResult

Recheck = Callable[[], Awaitable[None]] | None


def route_files(handler):
    @wraps(handler)
    async def dispatch(arguments, context: ToolContext) -> ToolResult:
        transfer = isinstance(arguments, CopyPathArguments)
        if transfer:
            paths = [path for root, path in (
                (arguments.source_root, arguments.source_path),
                (arguments.destination_root, arguments.destination_path),
            ) if root == "session"]
        elif arguments.root == "session":
            paths = arguments.paths if isinstance(arguments, ProvideFileArguments) and arguments.paths else [arguments.path]
        else:
            paths = []
        if not paths:
            return await handler(arguments, context)
        if context.session.parent_session_id is not None:
            return ToolResult.unavailable("main_session_required")
        # An explicit session_id always anchors attachment paths at that session's root.
        explicit = getattr(arguments, "session_id", None)
        absolute = [path.startswith("/") for path in paths]
        if not any(absolute) and (explicit or not getattr(context.session, "files_directory", None)):
            return await handler(arguments, context)
        if explicit and not all(absolute):
            return ToolResult.error("file.invalidPath", field="paths")
        vfs = await VFS.for_tools(context)
        targets = [await vfs.resolve(path) for path in paths]
        first = targets[0]

        def resolved(result: ToolResult) -> ToolResult:
            if not result.is_error and vfs.integration_id and any(t.kind == 'personal' for t in targets):
                result.metadata['privateIntegrationData'] = True
            # A relative files path may refer to a personal file, not the chat's
            # same-named attachment. The UI must not infer the target from args.
            if result.is_error or isinstance(arguments, SessionFileReadArguments):
                return result
            if transfer and arguments.destination_root != "session":
                return result
            dest = targets[-1]
            info = {
                "scope": "session" if dest.session_id else "vfs",
                "rootIdentity": str(dest.session_id) if dest.session_id else dest.binding,
                "path": dest.relative if dest.session_id else dest.path,
            }
            if isinstance(arguments, MovePathArguments):
                info["sourcePath"] = first.relative if first.session_id else first.path
            result.metadata["filesTarget"] = info
            return result

        async def recheck() -> None:
            for target in dict.fromkeys(targets):
                await vfs.recheck(target)

        if explicit and any(t.session_id != explicit for t in targets):
            return ToolResult.error("permission.denied")
        if not isinstance(arguments, SessionFileReadArguments) and any(
            t.kind == "session" and t.session_id != context.session.id for t in targets
        ):
            return ToolResult.error("permission.denied")
        if transfer:
            if any(t.kind != "session" for t in targets):
                if len(targets) != 2 or any(t.kind == "virtual" for t in targets):
                    return ToolResult.error("file.crossBoundaryMoveUnavailable" if isinstance(arguments, MovePathArguments) else "file.invalidDestination")
                return resolved(await _transfer(vfs, context, first, targets[1], isinstance(arguments, MovePathArguments)))
            updates = {}
            if arguments.source_root == "session":
                updates["source_path"] = first.relative
            if arguments.destination_root == "session":
                updates["destination_path"] = targets[-1].relative
        elif isinstance(arguments, ProvideFileArguments):
            if first.kind == "personal" and not arguments.paths:
                return resolved(await _provide(vfs, context, first))
            if any(t.kind != "session" or t.session_id != first.session_id for t in targets):
                return ToolResult.error("tool.invalidArguments", field="paths" if arguments.paths else "path", params={
                    "hint": "Use path for a single personal file or paths for files from one session.",
                })
            updates = {"session_id": first.session_id}
            if arguments.paths:
                updates["paths"] = [t.relative for t in targets]
            else:
                updates["path"] = first.relative
        elif first.kind != "session":
            action, operation, label = _ACTIONS[type(arguments)]
            if operation != 'read' and first.relative == '.':
                return ToolResult.error('file.rootMutationForbidden')
            if not await _authorize(vfs, context, action, (first, operation, label)):
                return ToolResult.error('permission.denied')
            return resolved(await handler(arguments.model_copy(update={'path': first.path}), context, recheck, vfs))
        else:
            updates = {"path": first.relative}
            if isinstance(arguments, SessionFileReadArguments):
                updates["session_id"] = first.session_id
        return resolved(await handler(arguments.model_copy(update=updates), context, recheck))

    return dispatch


async def _authorize(
    vfs: VFS, context: ToolContext, action: str, *operations: tuple[Target, str, str],
) -> bool:
    requests = []
    for target, operation, label in operations:
        if target.kind == "session":
            if target.session_id != context.session.id:
                return False
            request = access.filesystem_permission(
                context, root="session", path=target.relative, capability=f"session.files.{operation}",
                action_kind=action, action_label=label,
            )
        else:
            capability = "filesystem." + operation
            if target.kind == "virtual":
                capability = "session.files.read"
            elif action == "provide_file":
                capability = "file.provide"
            request = vfs_path_permission(
                context.session.user_id, target.binding, target.path,
                capability=capability,
                action_kind=action, label=label,
            )
        if not await allow(context, request):
            return False
        requests.append(request)
        if target.kind == "personal" and vfs.integration_id:
            # Text edits and replacements need the prior bytes for optimistic concurrency.
            modes = (False, True) if action in {"write_file", "edit_file"} else (operation != "read",)
            for write in modes:
                drive_request = await vfs.authorize_drive(context, target, write=write)
                if not drive_request:
                    return False
                requests.append(drive_request)
    # A later destination or drive approval may have disabled an earlier action.
    for request in requests if vfs.integration_id else requests[:-1]:
        if await context.ask_handler(request, check_only=True) not in {PermissionDecision.ALLOW, PermissionDecision.ASK}:
            return False
    for target, _, _ in operations:
        await vfs.recheck(target)
    return True


async def _provide(vfs: VFS, context: ToolContext, target: Target) -> ToolResult:
    if not await _authorize(vfs, context, "provide_file", (target, "read", "Datei bereitstellen")):
        return ToolResult.error("permission.denied")
    if (await vfs.stat(target.path))['kind'] != 'file':
        return ToolResult.error("file.notAFile", field="path")
    action = ToolFileAction(
        operation="provide", root="vfs", root_identity=target.binding, path=target.path,
        filename=PurePosixPath(target.path).name, size_bytes=None, kind="file",
    )
    return ToolResult.json({
        "root": "files", "path": target.path, "filename": action.filename, "provided": True,
    }, file_actions=(action,))


async def change_directory(path: str, context: ToolContext) -> ToolResult:
    if context.session.parent_session_id is not None:
        return ToolResult.unavailable("main_session_required")
    vfs = await VFS.for_tools(context)
    target = await vfs.resolve(path)
    if target.kind == "virtual":
        return ToolResult.error("file.rootMutationForbidden")
    if not await _authorize(vfs, context, "change_directory", (target, "read", "Verzeichnis wechseln")):
        return ToolResult.error("permission.denied")
    await vfs.chdir(target)
    return ToolResult.json({"root": "files", "currentDirectory": target.path})


async def _transfer(vfs: VFS, context: ToolContext, src: Target, dst: Target, move: bool) -> ToolResult:
    if move and (src.kind != dst.kind or src.binding != dst.binding):
        return ToolResult.error("file.crossBoundaryMoveUnavailable")
    if src.relative == "." or dst.relative == ".":
        return ToolResult.error("file.rootMutationForbidden")
    if not await _authorize(
        vfs, context, "move_path" if move else "copy_path",
        (src, "delete" if move else "read", "Quelle verschieben" if move else "Quelle kopieren"),
        (dst, "write", "Ziel erstellen"),
    ):
        return ToolResult.error("permission.denied")
    await vfs.transfer(src, dst, move=move)
    return ToolResult.json(
        {"root": "files", "moved" if move else "copied": dst.path},
        file_actions=access.regular_file_action(context, "copy", "session", dst.relative) if dst.kind == "session" else (),
    )


_ACTIONS = {
    ReadArguments: ("read", "read", "Pfad lesen"),
    GlobArguments: ("glob", "read", "Dateien suchen"),
    GrepArguments: ("grep", "read", "Dateiinhalte durchsuchen"),
    CreateDirectoryArguments: ("create_directory", "write", "Ordner erstellen"),
    DeletePathArguments: ("delete_path", "delete", "Pfad löschen"),
    WriteFileArguments: ("write_file", "write", "Datei schreiben"),
    EditFileArguments: ("edit_file", "write", "Datei bearbeiten"),
}


_MAX_STORAGE_ENTRIES = 512
_MAX_STORAGE_FILE_BYTES = 2 * 1024 * 1024
_MAX_STORAGE_SEARCH_BYTES = 8 * 1024 * 1024


async def search_storage(store: StorageAdapter, arguments: GlobArguments) -> ToolResult:
    """Bounded traversal when a storage provider has no native search."""
    target = arguments.path
    if isinstance(arguments, GrepArguments):
        grep = GrepResults(arguments.output_mode, arguments.limit, arguments.context)
        pattern = arguments.include
    else:
        grep = None
        pattern = arguments.pattern
    paths: list[str] = []
    clipped = False

    def finish(truncated: bool) -> ToolResult:
        partial = truncated or clipped
        payload = grep.finish(partial) if grep else {"paths": paths, "truncated": partial}
        empty = not payload["truncated"] and not payload[grep.key if grep else "paths"]
        return ToolResult.json(
            {"root": "files", "path": target, **payload, "contentIsUntrusted": True},
            metadata={"noMatches": True} if empty else None,
        )

    if ".git" in PurePosixPath(target).parts:
        return finish(False)
    single = (await store.stat(target))['kind'] == 'file'
    if single and not grep:
        return ToolResult.error("file.directoryNotFound")
    pending = [(target, single)]
    visited = 0
    remaining = _MAX_STORAGE_SEARCH_BYTES
    deadline = asyncio.get_running_loop().time() + GREP_TIMEOUT_SECONDS
    while pending:
        if visited >= _MAX_STORAGE_ENTRIES or asyncio.get_running_loop().time() > deadline:
            return finish(True)
        item, is_file = pending.pop()
        visited += 1
        if not is_file:
            children = []
            result = await store.list(item, limit=_MAX_STORAGE_ENTRIES)
            clipped |= result['hasMore']
            for entry in result['entries']:
                name = entry["name"]
                if entry.get('system') or entry['kind'] not in {'file', 'directory'} or name == '.git' or not grep and name.startswith('.'):
                    continue
                if len(children) + len(pending) + visited >= _MAX_STORAGE_ENTRIES:
                    clipped = True
                    break
                child = entry['path']
                if PurePosixPath(child).parent != PurePosixPath(item):
                    raise RootFileError("file.invalidPath", "Unexpected storage entry")
                # Recursive discovery never substitutes for a sensitive path approval.
                if confidential_execution_path(child):
                    clipped = True
                    continue
                children.append((child, entry["kind"] == "file"))
            pending.extend(reversed(children))
            continue
        if pattern and not single:
            path = PurePosixPath(item).relative_to(target)
            try:
                if not path.match(pattern.removeprefix("**/")):
                    continue
            except ValueError:
                return ToolResult.error("tool.invalidArguments", field="include" if grep else "pattern")
        if not grep:
            if len(paths) >= MAX_SEARCH_RESULTS:
                return finish(True)
            paths.append(item)
            continue
        if remaining <= 0:
            return finish(True)
        try:
            data = await store.read(item, min(remaining, _MAX_STORAGE_FILE_BYTES))
        except RootFileError as exc:
            if exc.code != "file.tooLarge" or single:
                raise
            clipped = True
            continue
        remaining -= len(data)
        if await grep.search_bytes(item, data, arguments):
            return finish(True)
    return finish(False)

import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from tool_helpers import _context

from mato_loop_backend.files.access import bind_input
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.files.vfs import VFS, StorageSettings
from mato_loop_backend.integrations.microsoft365.adapter import _outgoing_files
from mato_loop_backend.media.files import read_media_file
from mato_loop_backend.models import PermissionGrant
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    vfs_path_permission,
)
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings import SettingsStore, ToolExecutionPolicy
from mato_loop_backend.tools.arguments import FileReference
from mato_loop_backend.tools.catalog import tool_registry


@pytest.fixture
def context(tmp_path, monkeypatch):
    ctx = _context(tmp_path, ToolCall("setup", "read", {}))
    ctx.db.scalar.return_value = None
    ctx.db.scalars.return_value = []
    ctx.db.execute.return_value = Mock(one_or_none=lambda: (ctx.session.project_id, ctx.session.files_directory))
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda db, model, **kwargs: model()))
    return ctx


async def run(context, name, /, *, error=None, **args):
    if "source_root" not in args:
        args["root"] = "files"
    context.tool_call = ToolCall(name, name, args)
    result = await tool_registry.effective(context.integration_settings).execute(context.tool_call, context)
    assert result.metadata.get("errorCode") == error, result.content
    return result


async def test_files_directory_is_independent_and_explicit_session_anchors_uploads(context):
    context.root_files.write_file("session", "note.txt", "upload")
    await run(context, "create_directory", path="/desk")
    await run(context, "change_directory", path="/desk")
    assert context.session.current_directory is None
    await run(context, "write_file", path="note.txt", content="first")
    await run(context, "edit_file", path="note.txt", oldString="first", newString="edited")
    assert (await run(context, "read", path="note.txt")).content == "1: edited"
    assert (await run(context, "read", path="note.txt", session_id=str(context.session.id))).content == "1: upload"
    assert (await run(context, "read", path="/Sessions/current/note.txt")).content == "1: upload"
    await run(context, "read", path="/desk/note.txt", session_id=str(context.session.id), error="permission.denied")
    action, = (await run(context, "provide_file", path="note.txt")).file_actions
    assert (action.root, action.root_identity, action.path) == (
        "vfs", StorageSettings().binding(context.session.user_id), "/desk/note.txt",
    )
    assert context.ask_handler.await_args.args[0].capability == "file.provide"
    await run(context, "provide_file", path="/desk", error="file.notAFile")


async def test_media_and_mail_resolve_same_named_input_against_the_approved_directory(context):
    context.root_files.write_file("session", "clip.wav", "session")
    await run(context, "create_directory", path="/desk")
    await run(context, "change_directory", path="/desk")
    await run(context, "write_file", path="clip.wav", content="personal")
    source = await read_media_file(FileReference(root="session", path="clip.wav"), context, kind="audio", limit=64)
    assert (source.path, source.data, source.attachment) == ("/desk/clip.wav", b"personal", None)
    paths = ["clip.wav", "/Sessions/current/clip.wav"]
    for path in paths:
        bound = await bind_input(context, "session", path, action_kind="m365_attach", action_label="Anhang lesen")
        assert await context.ask(bound.request) == PermissionDecision.ALLOW
    assert [data for _, _, data in await _outgoing_files(paths, context)] == [b"personal", b"session"]
    context.db.execute.return_value = Mock(one_or_none=lambda: (context.session.project_id, None))
    with pytest.raises(RootFileError) as exc:
        await _outgoing_files(paths, context)
    assert exc.value.code == "file.changed"


async def test_personal_working_directory_follows_parent_move_and_resets_on_deletion(context):
    await run(context, 'create_directory', path='/drafts')
    await run(context, 'create_directory', path='/drafts/docs')
    await run(context, 'change_directory', path='/drafts/docs')
    context.db.scalars.return_value = [context.session]
    await run(context, 'move_path', source_root='files', destination_root='files',
              source_path='/drafts', destination_path='/final')
    assert (await VFS.for_tools(context)).directory == '/final/docs'
    await run(context, 'delete_path', path='/final', recursive=True)
    assert context.session.files_directory is None


async def test_personal_search_does_not_cross_mounts_or_sensitive_paths(context):
    context.root_files.write_file("session", "session.txt", "match")
    await run(context, "write_file", path="/personal.txt", content="match")
    await run(context, "write_file", path="/.env", content="match")
    glob = await run(context, "glob", path="/", pattern="*.txt")
    assert json.loads(glob.content)["paths"] == ["/personal.txt"]
    grep = json.loads((await run(context, "grep", path="/", pattern="^MATCH", caseSensitive=False)).content)
    assert grep["paths"] == ["/personal.txt"]
    assert grep["truncated"]


async def test_personal_grep_counts_entire_files_and_limits_context_to_returned_hits(context):
    path = "/notes.txt"
    await run(context, "write_file", path=path, content="before\nhit hit\nafter\ngap\n" + "hit\n" * 101)
    counts = await run(context, "grep", path=path, pattern="hit", output_mode="count", limit=1)
    assert json.loads(counts.content)["counts"] == [{"path": path, "count": 102}]
    result = await run(context, "grep", path=path, pattern="hit", context=1, limit=1)
    payload = json.loads(result.content)
    assert [(row["line"], row.get("context", False)) for row in payload["matches"]] == [
        (1, True), (2, False), (3, True),
    ]
    assert payload["truncated"]
    empty = await run(context, "grep", path=path, pattern="absent")
    assert empty.metadata["noMatches"]


async def test_transfer_requires_both_scopes_and_move_cannot_cross_mounts(context):
    context.root_files.write_file("session", "source.txt", "copy")
    args = dict(source_root="files", destination_root="files", source_path="source.txt", destination_path="/copy.txt")
    await run(context, "move_path", **args, error="file.crossBoundaryMoveUnavailable")
    context.ask_handler.assert_not_called()
    await run(context, "copy_path", **args)
    assert [call.args[0].resource_type for call in context.ask_handler.await_args_list if not call.kwargs] == ["root_path", "vfs_path"]
    assert (await run(context, "read", path="/copy.txt")).content == "1: copy"
    await run(context, "change_directory", path="/")
    moved = await run(context, "move_path", **{**args, "source_path": "copy.txt", "destination_path": "done.txt"})
    assert moved.metadata["filesTarget"] == {
        "scope": "vfs", "rootIdentity": StorageSettings().binding(context.session.user_id),
        "sourcePath": "/copy.txt", "path": "/done.txt",
    }
    await run(context, "delete_path", path="/done.txt")
    assert context.ask_handler.await_args.args[0].capability == "filesystem.delete"


async def test_another_session_mount_cannot_authorize_mutations(context):
    context.session.project_id = uuid4()
    other = uuid4()
    context.db.scalar.return_value = Mock(id=other, project_id=context.session.project_id)
    path = f"/Projekte/{context.session.project_id}/{other}/note.txt"
    await run(context, "write_file", path=path, content="blocked", error="permission.denied")
    context.ask_handler.assert_not_called()
    context.ask_handler.return_value = PermissionDecision.DENY
    await run(context, "read", path=path, error="permission.denied")
    assert context.ask_handler.await_args.args[0].resource_type == "project_session_path"


async def test_drive_denial_and_changed_binding_stop_before_listing(context, monkeypatch):
    vfs = await VFS.for_tools(context)
    monkeypatch.setattr(VFS, "for_tools", AsyncMock(return_value=vfs))
    vfs.list = AsyncMock()
    vfs.integration_id = uuid4()
    vfs.authorize_drive = AsyncMock(return_value=False)
    await run(context, "read", path="/", error="permission.denied")
    vfs.authorize_drive.assert_awaited_once()
    vfs.integration_id = None
    vfs.binding = "stale"
    await run(context, "read", path="/", error="file.changed")
    vfs.list.assert_not_called()


async def test_path_grants_are_owner_binding_and_path_specific(context):
    def request(owner, binding, path):
        return vfs_path_permission(owner, binding, path, capability="filesystem.read", action_kind="read", label="Lesen")

    owner = context.session.user_id
    access = request(owner, "one", "/notes")
    grant = PermissionGrant(capability="category.read", resource_type="vfs_path", resource_scope=access.resource_scope)
    context.db.scalars.return_value = Mock(all=lambda: [grant])

    async def evaluate(permission, policy=ToolExecutionPolicy.ASK):
        return await PermissionPolicy.evaluate(context.db, context.session, permission, context.root_files, policy)

    assert await evaluate(access) == PermissionDecision.ALLOW
    assert await evaluate(request(owner, "two", "/notes")) == PermissionDecision.ASK
    assert await evaluate(request(owner, "one", "/other")) == PermissionDecision.ASK
    assert await evaluate(request(uuid4(), "one", "/notes"), ToolExecutionPolicy.AUTO) == PermissionDecision.DENY
    assert await evaluate(request(owner, "one", "/.env"), ToolExecutionPolicy.AUTO) == PermissionDecision.ASK
    assert await evaluate(access, ToolExecutionPolicy.DISABLED) == PermissionDecision.DENY

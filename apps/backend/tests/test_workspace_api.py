import hashlib
import json
import struct
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4
from zipfile import ZipFile

import pytest
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import workspace as workspace_route
from mato_loop_backend.api.routes.workspace import (
    FileScope,
    OpenScadFileRenderRequest,
    RenameEntryRequest,
    UpdateFileRequest,
)
from mato_loop_backend.api.workspace_service import _execution_error
from mato_loop_backend.execution.client import ExecutionClientError
from mato_loop_backend.files.service import FileRoot, RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import ChatSession, Message, PermissionGrant, UserAccount
from mato_loop_backend.settings import InstanceLimits


def _user() -> UserAccount:
    return UserAccount(id=uuid4(), username="test", password_hash="hash")


def _session_context(tmp_path: Path) -> tuple[workspace_route._FileContext, Path]:
    session_id = uuid4()
    storage = SessionStorage(tmp_path / "sessions")
    root = storage.provision(session_id)
    return (
        workspace_route._FileContext(
            root_files=RootFileService(session_id, session_storage=storage),
            root=FileRoot.SESSION,
        ),
        root,
    )


async def test_explorer_copy_numbers_session_files_and_dotted_directories(tmp_path, monkeypatch):
    context, root = _session_context(tmp_path)
    files = root / 'files'
    (files / 'Angebot.pdf').write_bytes(b'original')
    (files / 'Angebot - Kopie.pdf').write_bytes(b'keep')
    (files / 'docs.v2').mkdir()
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = MagicMock(all=lambda: [])
    monkeypatch.setattr(workspace_route, '_file_context', AsyncMock(return_value=context))
    for name, expected in [('Angebot.pdf', 'Angebot - Kopie (2).pdf'), ('docs.v2', 'docs.v2 - Kopie')]:
        payload = workspace_route.CopyMoveEntryRequest(path=name, destination=name, destination_scope='session')
        result = await workspace_route.copy_entry(payload, _user(), db, None, scope=FileScope.SESSION, rename_on_conflict=True)
        assert result['entry']['name'] == expected
    assert (files / 'Angebot - Kopie.pdf').read_bytes() == b'keep'
    assert (files / 'Angebot - Kopie (2).pdf').read_bytes() == b'original'


def test_openscad_render_request_accepts_frontend_revision_alias() -> None:
    request = OpenScadFileRenderRequest.model_validate(
        {"path": "model.scad", "expectedRevision": "a" * 64}
    )
    assert request.expected_revision == "a" * 64
    assert request.output == "preview"


@pytest.mark.parametrize(
    ("code", "status_code"),
    [
        ("file.changed", 409),
        ("file.accessDenied", 403),
        ("file.pathNotFound", 404),
        ("file.unavailable", 500),
        ("file.operationTooLarge", 413),
        ("openscad.renderFailed", 422),
        ("executionAgent.timeout", 504),
        ("executionAgent.protocolError", 502),
        ("executionAgent.unavailable", 503),
    ],
)
def test_openscad_render_maps_status_without_exposing_diagnostics(
    code: str, status_code: int
) -> None:
    error = workspace_route._openscad_render_api_error(
        ExecutionClientError(code, {"diagnostics": "private"})
    )
    assert error.status_code == status_code
    assert error.params is None


async def test_file_context_hides_foreign_sessions() -> None:
    user = _user()
    foreign = ChatSession(id=uuid4(), user_id=uuid4(), title="Foreign")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = foreign

    with pytest.raises(ApiError) as exc_info:
        await workspace_route._file_context(
            FileScope.SESSION,
            foreign.id,
            user,
            db,
            instance_limits=InstanceLimits(),
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "session.notFound"


async def test_git_changes_uses_owned_agent_and_validates_response(monkeypatch) -> None:
    user, session_id, agent_id = _user(), uuid4(), uuid4()
    context = workspace_route._FileContext(
        agent_id=agent_id, current_directory="/repo", agent_operations=frozenset({"git.changes"}),
    )
    resolve = AsyncMock(return_value=context)
    request = AsyncMock(return_value={"repository": "/repo", "files": [{
        "path": "../secret", "status": "modified", "additions": 1, "deletions": 0,
    }], "truncated": False})
    monkeypatch.setattr(workspace_route, "_file_context", resolve)
    monkeypatch.setattr(workspace_route, "_agent_request", request)
    db = AsyncMock(spec=AsyncSession)
    with pytest.raises(ApiError) as error:
        await workspace_route.get_git_changes(user, db, session_id, agent_id, "/repo")
    assert error.value.code == "executionAgent.protocolError"
    resolve.assert_awaited_once_with(
        FileScope.FILESYSTEM, session_id, user, db, execution_agent_id=agent_id, current_directory="/repo",
    )
    request.assert_awaited_once_with(context, "git.changes", {"path": "/repo"}, timeout=60)


async def test_git_changes_hides_foreign_session() -> None:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    foreign = ChatSession(id=uuid4(), user_id=uuid4(), title="Foreign")
    db.get.return_value = foreign
    with pytest.raises(ApiError) as error:
        await workspace_route.get_git_changes(_user(), db, foreign.id)
    assert error.value.code == "session.notFound"


def test_git_diff_response_accepts_256_kib_per_side() -> None:
    before, after = "a" * (256 * 1024), "b" * (256 * 1024)
    result = workspace_route.GitFileDiffResponse.model_validate({
        "repository": "/repo",
        "file": {"path": "large.txt", "status": "modified", "additions": 1, "deletions": 1},
        "before": before, "after": after, "reason": None,
    })
    assert (result.before, result.after) == (before, after)


@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", ".git/config", "a/../../secret"])
async def test_git_changes_rejects_invalid_paths_before_dispatch(path) -> None:
    with pytest.raises(ApiError) as error:
        await workspace_route.get_git_changes(_user(), AsyncMock(), uuid4(), file=path)
    assert error.value.code == "file.invalidPath"


async def test_git_review_restores_only_marks_for_matching_diffs(monkeypatch) -> None:
    user, session_id, agent_id = _user(), uuid4(), uuid4()
    session = ChatSession(id=session_id, user_id=user.id, control_center={"tabs": []},
                          preferred_execution_agent_id=agent_id, current_directory="/repo")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = session
    scope = workspace_route._review_scope(agent_id, "/repo", "develop", None)
    for path in ("current.txt", "changed.txt"):
        await workspace_route.set_git_review_mark(workspace_route.GitReviewMark(
            target_branch="develop", scope=scope, file=path, revision="a" * 64, viewed=True,
        ), user, db, session_id)
    head_scope = workspace_route._review_scope(agent_id, "/repo", None, None)
    await workspace_route.set_git_review_mark(workspace_route.GitReviewMark(
        scope=head_scope, file="changed.txt", revision="b" * 64, viewed=True,
    ), user, db, session_id)
    context = workspace_route._FileContext(
        agent_id=agent_id, current_directory="/repo", agent_operations=frozenset({"git.review", "git.review.head"}),
    )
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    monkeypatch.setattr(workspace_route, "_agent_request", AsyncMock(return_value={
        "repository": "/repo", "baseCommit": "0" * 40, "truncated": False,
        "files": [dict(path=path, revision=revision * 64, status="modified", additions=1, deletions=0)
                  for path, revision in [("current.txt", "a"), ("changed.txt", "b")]],
    }))
    db.scalar.return_value = session.control_center
    target = await workspace_route.get_git_review(user, db, session_id, "develop")
    head = await workspace_route.get_git_review(user, db, session_id)
    assert (target["viewed"], head["viewed"]) == (["current.txt"], ["changed.txt"])


async def test_owner_explorer_resolves_explicit_session_across_projects() -> None:
    user = _user()
    project_id = uuid4()
    current = ChatSession(id=uuid4(), user_id=user.id, project_id=project_id, title="Current")
    owner = ChatSession(id=uuid4(), user_id=user.id, project_id=uuid4(), title="Owner")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [current, owner]

    context = await workspace_route._file_context(
        FileScope.SESSION,
        current.id,
        user,
        db,
        root_identity=str(owner.id),
        instance_limits=InstanceLimits(),
    )

    assert context.root_files is not None
    assert context.root_files.session_id == owner.id
    statement = db.scalar.await_args.args[0]
    assert current.project_id not in statement.compile().params.values()
    assert owner.id in statement.compile().params.values()
    assert user.id in statement.compile().params.values()


async def test_file_context_rejects_unknown_or_unowned_root() -> None:
    user = _user()
    current = ChatSession(id=uuid4(), user_id=user.id, project_id=uuid4(), title="Current")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [current, None]

    with pytest.raises(ApiError) as exc_info:
        await workspace_route._file_context(
            FileScope.SESSION,
            current.id,
            user,
            db,
            root_identity=str(uuid4()),
            instance_limits=InstanceLimits(),
        )

    assert exc_info.value.code == "file.fileNotFound"


@pytest.mark.parametrize(
    ("agent_code", "status_code", "api_code"),
    [
        ("path.notFound", 404, "file.pathNotFound"),
        ("path.accessDenied", 403, "file.accessDenied"),
        ("path.notFile", 400, "file.notAFile"),
        ("path.symlinkUnsupported", 400, "file.symlinkForbidden"),
        ("path.unavailable", 500, "file.unavailable"),
    ],
)
def test_workspace_maps_file_access_errors(
    agent_code: str, status_code: int, api_code: str
) -> None:
    error = _execution_error(agent_code)
    assert error.status_code == status_code
    assert error.code == api_code


@pytest.mark.parametrize("quota_bytes", [None, 8 * 1024 * 1024])
async def test_usage_reports_all_owned_sessions_and_effective_quota(
    tmp_path: Path, monkeypatch, quota_bytes
) -> None:
    storage = SessionStorage(tmp_path / "sessions")
    project_id = uuid4()
    first_id = uuid4()
    second_id = uuid4()
    user = _user()
    storage.provision(first_id)
    storage.register_owners([(first_id, user.id)])
    storage.provision(second_id, project_id, user_id=user.id)
    foreign_id = uuid4()
    foreign = storage.provision(foreign_id, user_id=uuid4())
    (foreign / "files" / "private.bin").write_bytes(b"x" * 1000)
    first = RootFileService(first_id, session_storage=storage, user_id=user.id)
    second = RootFileService(
        second_id,
        session_storage=SessionStorage(storage.sessions_dir, storage.projects_dir),
        project_id=project_id,
        user_id=user.id,
        user_quota_bytes=quota_bytes,
    )
    first.write_file(FileRoot.SESSION, "shared.txt", "shared project data")
    expected_usage = first.session_usage() + second.session_usage()
    context = workspace_route._FileContext(root_files=second, root=FileRoot.SESSION)
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    to_thread = AsyncMock(side_effect=lambda function, *args: function(*args))
    monkeypatch.setattr(workspace_route.asyncio, "to_thread", to_thread)

    response = await workspace_route.get_workspace_usage(
        user, AsyncMock(spec=AsyncSession), second_id
    )

    assert response.model_dump(by_alias=True) == {
        "scope": "user",
        "usedBytes": expected_usage,
        "quotaBytes": quota_bytes,
    }
    to_thread.assert_awaited_once_with(second.user_usage)


async def test_usage_hides_foreign_session(monkeypatch) -> None:
    user = _user()
    foreign = ChatSession(id=uuid4(), user_id=uuid4(), title="Foreign")
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = foreign
    monkeypatch.setattr(
        "mato_loop_backend.api.workspace_service.SettingsStore.load",
        AsyncMock(return_value=InstanceLimits()),
    )

    with pytest.raises(ApiError) as exc_info:
        await workspace_route.get_workspace_usage(user, db, foreign.id)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "session.notFound"


async def test_filesystem_scope_without_agent_context_is_rejected() -> None:
    with pytest.raises(ApiError) as exc_info:
        await workspace_route._file_context(
            FileScope.FILESYSTEM,
            None,
            _user(),
            AsyncMock(spec=AsyncSession),
            instance_limits=InstanceLimits(),
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "file.workspaceNotSelected"


async def test_provided_download_follows_file_identity_and_reads_current_bytes(tmp_path, monkeypatch):
    context, _ = _session_context(tmp_path)
    files = context.root_files
    files.write_file("session", "report.txt", "original")
    revision = files.working_revision("report.txt")
    message = Message(id=uuid4(), session_id=files.session_id, role="tool", provider_data={"_matoloop": {
        "fileActions": [{
            "operation": "provide", "kind": "file", "root": "session", "rootIdentity": str(files.session_id),
            "path": "report.txt", "filename": "report.txt", "sizeBytes": 8,
            "fileId": str(revision.file_id), "fileRevision": revision.revision,
        }],
    }})
    files.move_path("session", "report.txt", "session", "renamed.txt")
    files.edit_text_file("session", "renamed.txt", "original", "updated")
    files.write_file("session", "report.txt", "different file")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = message
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    response = await workspace_route.provided_file(files.session_id, message.id, 0, "download", MagicMock(), _user(), db)
    assert b"".join([part async for part in response.body_iterator]) == b"updated"


async def test_personal_write_rechecks_storage_after_revoking_grants(tmp_path, monkeypatch):
    from mato_loop_backend.files import vfs

    user, settings = _user(), vfs.StorageSettings()
    binding = settings.binding(user.id)
    changed = vfs.StorageSettings(provider="onedrive", integration_id=uuid4())
    storage = SessionStorage(tmp_path / "sessions")
    monkeypatch.setattr(vfs, "SessionStorage", lambda: storage)
    monkeypatch.setattr(vfs.SettingsStore, "load", AsyncMock(side_effect=[settings, InstanceLimits(), changed]))
    db = AsyncMock(spec=AsyncSession)
    grant = PermissionGrant(resource_type="vfs_path", resource_scope=json.dumps(
        {"owner": str(user.id), "binding": binding, "path": "/note.txt"}, separators=(",", ":"), sort_keys=True,
    ))
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.all.return_value = [grant]
    tree = vfs.VFS(db, user.id, settings, InstanceLimits())
    await tree.write("/note.txt", b"old")
    edit = UpdateFileRequest(path="/note.txt", content="new", expected_revision=hashlib.sha256(b"old").hexdigest())
    with pytest.raises(ApiError) as error:
        await workspace_route.update_file(edit, user, db, scope=FileScope.VFS, root_identity=binding)
    assert error.value.code == "file.changed"
    db.delete.assert_awaited_once_with(grant)
    assert await tree.read("/note.txt", 10) == b"old"


async def test_provided_personal_download_uses_live_path_and_rechecks_binding(tmp_path, monkeypatch):
    from mato_loop_backend.files import vfs

    user, settings = _user(), vfs.StorageSettings()
    storage = SessionStorage(tmp_path / "sessions")
    monkeypatch.setattr(vfs, "SessionStorage", lambda: storage)
    changed = vfs.StorageSettings(provider="onedrive", integration_id=uuid4())
    monkeypatch.setattr(vfs.SettingsStore, "load", AsyncMock(side_effect=[settings, InstanceLimits(), changed]))
    reference = {
        "operation": "provide", "root": "vfs", "kind": "file", "rootIdentity": settings.binding(user.id),
        "path": "/note.txt", "filename": "note.txt", "sizeBytes": None,
    }
    message = Message(
        id=uuid4(), session_id=uuid4(), role="tool",
        provider_data={"_matoloop": {"fileActions": [reference]}},
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = message
    args = (message.session_id, message.id, 0, "download", MagicMock(), user, db)
    tree = vfs.VFS(db, user.id, settings, InstanceLimits())
    await tree.adapter.write("note.txt", b"current")
    assert (await workspace_route.provided_file(*args)).body == b"current"
    with pytest.raises(ApiError) as error:
        await workspace_route.provided_file(*args)
    assert error.value.code == "file.changed"


def test_personal_references_exclude_mounts_and_mixed_file_identities():
    action = {
        "operation": "provide", "root": "vfs", "kind": "file", "rootIdentity": "a" * 64,
        "path": "/note.txt", "filename": "note.txt", "sizeBytes": None,
    }
    invalid = [
        {**action, "path": "/Sessions/current/note.txt"},
        {**action, "path": "/../note.txt"},
        {**action, "rootIdentity": str(uuid4())},
        {**action, "fileRevision": 1},
        {**action, "kind": "directory"},
    ]
    message = Message(role="tool", provider_data={"_matoloop": {"fileActions": invalid}})
    assert workspace_route.public_file_actions(message) == []


@pytest.mark.parametrize("action", ["download", "content", "target"])
async def test_provided_download_rejects_unowned_message_before_file_access(monkeypatch, action):
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    access = AsyncMock()
    monkeypatch.setattr(workspace_route, "_file_context", access)
    with pytest.raises(ApiError) as error:
        await workspace_route.provided_file(uuid4(), uuid4(), 0, action, MagicMock(), _user(), db)
    assert error.value.code == "file.fileNotFound"
    access.assert_not_awaited()


@pytest.mark.parametrize(
    ("filename", "data", "media_type"),
    [
        ("image.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml"),
        ("sound.mp3", b"audio", "audio/mpeg"),
        ("video.mp4", b"video", "video/mp4"),
        ("model.off", b"OFF\n3 1 0\n0 0 0\n1 0 0\n0 1 0\n3 0 1 2\n", "model/vnd.off"),
    ],
)
async def test_provided_content_follows_file_identity(tmp_path, monkeypatch, filename, data, media_type):
    context, _ = _session_context(tmp_path)
    files = context.root_files
    files.write_file("session", filename, data.decode())
    revision = files.working_revision(filename)
    message = Message(id=uuid4(), session_id=files.session_id, role="tool", provider_data={"_matoloop": {
        "fileActions": [{
            "operation": "provide", "kind": "file", "root": "session", "rootIdentity": str(files.session_id),
            "path": filename, "filename": filename, "sizeBytes": len(data),
            "fileId": str(revision.file_id), "fileRevision": revision.revision,
        }],
    }})
    files.move_path("session", filename, "session", "renamed-" + filename)
    files.write_file("session", filename, "different file")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = message
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    response = await workspace_route.provided_file(files.session_id, message.id, 0, "content", MagicMock(), _user(), db)
    assert (response.body, response.media_type) == (data, media_type)


@pytest.mark.parametrize("filename", ["sound.mp3", "video.mp4"])
async def test_session_media_content_rejects_oversized_current_file(tmp_path, monkeypatch, filename):
    context, root = _session_context(tmp_path)
    context.instance_limits = InstanceLimits(max_upload_mib=1)
    (root / "files" / filename).write_bytes(b"x" * (1024 * 1024 + 1))
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    with pytest.raises(ApiError) as error:
        await workspace_route.preview_image(_user(), AsyncMock(spec=AsyncSession), filename)
    assert error.value.code == "file.tooLarge"


async def test_download_streams_the_bound_session_file(tmp_path: Path, monkeypatch) -> None:
    context, root = _session_context(tmp_path)
    (root / "files" / "report.bin").write_bytes(b"streamed report")

    async def file_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(workspace_route, "_file_context", file_context)
    response = await workspace_route.download_file(
        _user(),
        AsyncMock(spec=AsyncSession),
        "report.bin",
        scope=FileScope.SESSION,
        session_id=context.root_files.session_id,
    )
    body = b"".join([chunk async for chunk in response.body_iterator])

    assert body == b"streamed report"
    assert response.media_type == "application/octet-stream"
    assert "filename*=UTF-8''report.bin" in response.headers["content-disposition"]


@pytest.mark.parametrize("source", ["session", "computer"])
async def test_download_archives_folders_from_both_roots(
    tmp_path: Path, monkeypatch, source: str
) -> None:
    context, _ = _session_context(tmp_path)
    request = MagicMock()
    if source == "session":
        context.root_files.create_directory("session", "reports")
        context.root_files.write_file("session", "reports/a.txt", "alpha")
        path = "reports"
    else:
        context = workspace_route._FileContext(
            current_directory="/work", agent_id=uuid4(),
            agent_operations=frozenset(
                {"filesystem.stat", "filesystem.list", "filesystem.export"}
            ),
        )
        path = "/work/reports"
        monkeypatch.setattr(
            workspace_route,
            "_agent_request",
            AsyncMock(side_effect=[{
                "path": path, "kind": "directory", "size": None, "modifiedAt": 0.0,
            }, {
                "entries": [{
                    "path": f"{path}/a.txt", "name": "a.txt", "kind": "file",
                    "size": 5, "modifiedAt": 0.0,
                }],
                "hasMore": False,
                "nextOffset": None,
            }]),
        )
        monkeypatch.setattr(
            workspace_route.ExecutionClient, "open_export", AsyncMock(return_value=BytesIO(b"alpha")),
        )

    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    response = await workspace_route.download_file(
        _user(), AsyncMock(spec=AsyncSession), path, request=request,
        scope=FileScope.SESSION if source == "session" else FileScope.FILESYSTEM,
        session_id=context.root_files.session_id if context.root_files else None,
        archive="zip",
    )
    body = b"".join([chunk async for chunk in response.body_iterator])

    with ZipFile(BytesIO(body)) as archive:
        assert archive.read("reports/a.txt") == b"alpha"
    assert response.media_type == "application/zip"
    assert response.headers["content-length"] == str(len(body))
    assert "filename*=UTF-8''reports.zip" in response.headers["content-disposition"]


async def test_explorer_mutations_stay_in_open_session_folder(tmp_path: Path, monkeypatch) -> None:
    active, active_root = _session_context(tmp_path)
    other, other_root = _session_context(tmp_path)
    user, db = _user(), AsyncMock(spec=AsyncSession)
    db.scalars.return_value = MagicMock()
    identity = str(other.root_files.session_id)

    async def resolve(*args, root_identity=None, **kwargs):
        return other if root_identity == identity else active

    monkeypatch.setattr(workspace_route, '_file_context', resolve)
    params = dict(scope=FileScope.SESSION, session_id=active.root_files.session_id, root_identity=identity)
    for root in (active_root, other_root):
        (root / 'files' / 'note.txt').write_bytes(b'old')
    await workspace_route.update_file(UpdateFileRequest(
        path='note.txt', content='new', expected_revision=hashlib.sha256(b'old').hexdigest(),
    ), user, db, **params)
    assert (other_root / 'files' / 'note.txt').read_bytes() == b'new'
    await workspace_route.delete_entry('note.txt', user, db, **params)
    assert not (other_root / 'files' / 'note.txt').exists()
    assert (active_root / 'files' / 'note.txt').read_bytes() == b'old'


async def test_session_preview_edit_and_image_validation(tmp_path: Path, monkeypatch) -> None:
    context, root = _session_context(tmp_path)
    markdown = b"# Title\n![Remote](https://example.com/x.png)"
    (root / "files" / "readme.md").write_bytes(markdown)
    image_data = BytesIO()
    Image.new("RGB", (2, 3), "red").save(image_data, format="PNG")
    (root / "files" / "image.png").write_bytes(image_data.getvalue())

    async def file_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(workspace_route, "_file_context", file_context)
    db = AsyncMock(spec=AsyncSession)
    rows = MagicMock()
    rows.all.return_value = []
    db.scalars.return_value = rows
    user = _user()

    entries = await workspace_route.list_entries(
        user,
        db,
        path=".",
        offset=0,
        scope=FileScope.SESSION,
        session_id=context.root_files.session_id,
    )
    preview = await workspace_route.preview_file(
        user,
        db,
        "readme.md",
        scope=FileScope.SESSION,
        session_id=context.root_files.session_id,
    )
    image = await workspace_route.preview_image(
        user,
        db,
        "image.png",
        scope=FileScope.SESSION,
        session_id=context.root_files.session_id,
    )
    updated = await workspace_route.update_file(
        UpdateFileRequest(
            path="readme.md",
            content="updated",
            expected_revision=hashlib.sha256(markdown).hexdigest(),
        ),
        user,
        db,
        scope=FileScope.SESSION,
        session_id=context.root_files.session_id,
    )

    assert {entry["path"] for entry in entries["entries"]} == {
        "image.png",
        "readme.md",
    }
    assert preview["kind"] == "markdown"
    assert preview["revision"] == hashlib.sha256(markdown).hexdigest()
    assert image.media_type == "image/png"
    assert image.headers["cache-control"] == "private, no-store"
    assert updated["revision"] == hashlib.sha256(b"updated").hexdigest()
    revisions = context.root_files.list_revisions("readme.md")
    assert [item.revision for item in revisions] == [2, 1]
    with context.root_files.open_revision("readme.md", 1) as original:
        assert original.read() == markdown
    assert (root / "files" / "readme.md").read_text(encoding="utf-8") == "updated"


async def test_revision_api_activates_without_deleting_and_rejects_stale_confirmation(
    tmp_path: Path, monkeypatch
) -> None:
    context, root = _session_context(tmp_path)
    service = context.root_files
    service.write_file(FileRoot.SESSION, "notes.txt", "one")
    service.write_file(
        FileRoot.SESSION,
        "notes.txt",
        "two",
        mode="replace",
        expected_sha256=hashlib.sha256(b"one").hexdigest(),
    )
    service.write_file(
        FileRoot.SESSION,
        "notes.txt",
        "three",
        mode="replace",
        expected_sha256=hashlib.sha256(b"two").hexdigest(),
    )

    async def file_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(workspace_route, "_file_context", file_context)
    clear_grants = AsyncMock()
    monkeypatch.setattr(workspace_route, "_clear_context_grants", clear_grants)
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    listed = await workspace_route.list_file_revisions(
        user, db, "notes.txt", service.session_id
    )
    preview = await workspace_route.preview_file_revision(
        1, user, db, "notes.txt", service.session_id
    )

    assert [item["revision"] for item in listed["items"]] == [3, 2, 1]
    assert preview["content"] == "one"
    current = listed["items"][0]
    payload = workspace_route.RevisionActivationRequest(
        path="notes.txt",
        fileId=listed["fileId"],
        expectedCurrentRevision=current["revision"],
    )
    activate = MagicMock(wraps=service.activate_revision)
    monkeypatch.setattr(service, "activate_revision", activate)
    db.commit.side_effect = RuntimeError("commit failed")
    with pytest.raises(RuntimeError, match="commit failed"):
        await workspace_route.activate_file_revision(
            1, payload, user, db, service.session_id
        )
    assert activate.call_count == 0
    assert (root / "files" / "notes.txt").read_text(encoding="utf-8") == "three"
    db.commit.side_effect = None

    activated = await workspace_route.activate_file_revision(
        1,
        payload,
        user,
        db,
        service.session_id,
    )

    assert activated.current_revision == 1
    assert activated.current_sha256 == hashlib.sha256(b"one").hexdigest()
    assert (root / "files" / "notes.txt").read_text(encoding="utf-8") == "one"
    assert [item.revision for item in service.list_revisions("notes.txt")] == [3, 2, 1]

    with pytest.raises(ApiError) as stale:
        await workspace_route.activate_file_revision(
            1, payload, user, db, service.session_id
        )
    assert stale.value.code == "file.changed"
    assert clear_grants.await_count == 3
    assert db.commit.await_count == 3

    service.write_file(
        FileRoot.SESSION, "notes.txt", "four", mode="replace",
        expected_sha256=hashlib.sha256(b"one").hexdigest(),
    )
    assert [item.revision for item in service.list_revisions("notes.txt")] == [4, 3, 2, 1]


@pytest.mark.parametrize("filename,kind", [
    ("notes.txt", "text"), ("notes.md", "markdown"), ("model.scad", "openscad"),
    ("image.png", "image"), ("image.svg", "image"), ("model.stl", "stl"),
    ("song.MP3", "audio"), ("manual.pdf", "pdf"),
])
async def test_historical_preview_and_content_use_exact_revision_bytes(
    tmp_path: Path, monkeypatch, filename: str, kind: str,
) -> None:
    context, _root = _session_context(tmp_path)
    service = context.root_files
    data = b"first\r\n"
    if filename.endswith(".png"):
        image = BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        data = image.getvalue()
    elif filename.endswith(".svg"):
        data = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    elif filename.endswith(".stl"):
        data = bytes(80) + struct.pack("<I", 1) + struct.pack("<12fH", *(0.0,) * 12, 0)
    elif filename.endswith(".pdf"):
        from document_helpers import pdf_bytes
        data = pdf_bytes()
    original = service.create_output_file(filename, data)
    service.append_output_revision(original.file_id, b"current bytes")
    get_context = AsyncMock(return_value=context)
    monkeypatch.setattr(workspace_route, "_file_context", get_context)
    user, db = _user(), AsyncMock(spec=AsyncSession)
    args = (1, user, db, original.path, service.session_id)
    kwargs = {"root_identity": str(service.session_id), "file_id": original.file_id}
    preview = await workspace_route.preview_file_revision(*args, **kwargs)
    assert preview["kind"] == kind
    get_context.assert_awaited_with(
        FileScope.SESSION, service.session_id, user, db, root_identity=str(service.session_id)
    )
    if kind in {"image", "stl", "audio", "pdf"}:
        response = await workspace_route.content_file_revision(*args, **kwargs)
        assert response.body == data
        assert response.headers["x-content-type-options"] == "nosniff"
    else:
        assert preview["content"] == data.decode()
        assert preview["revision"] == hashlib.sha256(data).hexdigest()
    response = await workspace_route.download_file_revision(*args, **kwargs)
    assert b"".join([chunk async for chunk in response.body_iterator]) == data
    with pytest.raises(ApiError) as missing:
        await workspace_route.preview_file_revision(*args, **{**kwargs, "file_id": uuid4()})
    assert missing.value.code == "file.revisionNotFound"


async def test_historical_content_rejects_unsafe_svg(tmp_path: Path, monkeypatch) -> None:
    context, _root = _session_context(tmp_path)
    service = context.root_files
    revision = service.create_output_file(
        "unsafe.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    )
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    args = (1, _user(), AsyncMock(spec=AsyncSession), revision.path, service.session_id)
    assert await workspace_route.preview_file_revision(*args) == {"kind": "none", "reason": "unsafeSvg"}
    with pytest.raises(ApiError) as unsafe:
        await workspace_route.content_file_revision(*args)
    assert unsafe.value.code == "file.previewUnavailable"


@pytest.mark.parametrize("endpoint", [
    workspace_route.preview_file_revision,
    workspace_route.content_file_revision,
    workspace_route.download_file_revision,
])
async def test_historical_endpoints_reject_foreign_owners_and_roots(monkeypatch, endpoint) -> None:
    user = _user()
    session = ChatSession(id=uuid4(), user_id=uuid4(), title="Foreign")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = session
    monkeypatch.setattr(
        "mato_loop_backend.api.workspace_service.SettingsStore.load",
        AsyncMock(return_value=InstanceLimits()),
    )
    with pytest.raises(ApiError) as foreign:
        await endpoint(1, user, db, "notes.md", session.id, file_id=uuid4())
    assert foreign.value.code == "session.notFound"
    session.user_id = user.id
    with pytest.raises(ApiError) as wrong_root:
        await endpoint(1, user, db, "notes.md", session.id, root_identity=str(uuid4()), file_id=uuid4())
    assert wrong_root.value.code == "file.fileNotFound"


@pytest.mark.parametrize("agent", [False, True])
async def test_audio_preview_and_content(tmp_path: Path, monkeypatch, agent: bool) -> None:
    context, root = _session_context(tmp_path)
    data = b"ID3\xff\x00audio"
    path = "song.MP3"
    (root / "files" / path).write_bytes(data)
    if agent:
        context = workspace_route._FileContext(agent_id=uuid4(), current_directory="/work")
        path = "/work/song.MP3"
        monkeypatch.setattr(workspace_route, "_agent_request", AsyncMock(return_value={
            "path": path, "kind": "file", "size": len(data), "modifiedAt": 0.0,
        }))
        monkeypatch.setattr(workspace_route.ExecutionClient, "open_export", AsyncMock(return_value=BytesIO(data)))
    monkeypatch.setattr(workspace_route, "_file_context", AsyncMock(return_value=context))
    args = (_user(), AsyncMock(spec=AsyncSession), path)
    preview = await workspace_route.preview_file(*args, request=MagicMock())
    content = await workspace_route.preview_image(*args, request=MagicMock())
    assert (preview, content.media_type, content.body) == (
        {"kind": "audio", "mimeType": "audio/mpeg"}, "audio/mpeg", data,
    )


async def test_preview_validates_stl_and_static_svg(tmp_path: Path, monkeypatch) -> None:
    context, root = _session_context(tmp_path)
    stl = bytes(80) + struct.pack("<I", 1) + struct.pack("<12fH", *(0.0,) * 12, 0)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'
    (root / "files" / "model.stl").write_bytes(stl)
    (root / "files" / "image.svg").write_bytes(svg)

    async def file_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(workspace_route, "_file_context", file_context)
    user = _user()
    db = AsyncMock(spec=AsyncSession)

    stl_preview = await workspace_route.preview_file(user, db, "model.stl")
    stl_content = await workspace_route.preview_image(user, db, "model.stl")
    svg_preview = await workspace_route.preview_file(user, db, "image.svg")
    svg_content = await workspace_route.preview_image(user, db, "image.svg")

    assert stl_preview == {"kind": "stl"}
    assert stl_content.media_type == "model/stl"
    assert stl_content.body == stl
    assert svg_preview == {"kind": "image", "mimeType": "image/svg+xml"}
    assert svg_content.body == svg
    assert "default-src 'none'" in svg_content.headers["content-security-policy"]


async def test_rename_session_entry_clears_exact_grants(tmp_path: Path, monkeypatch) -> None:
    context, root = _session_context(tmp_path)
    session_id = context.root_files.session_id
    (root / "files" / "old.txt").write_text("old", encoding="utf-8")

    async def file_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(workspace_route, "_file_context", file_context)
    grants = [
        PermissionGrant(
            session_id=session_id,
            capability="filesystem.write",
            resource_type="root_path",
            resource_scope=json.dumps(
                {"identity": str(session_id), "path": path, "root": "session"}
            ),
        )
        for path in ("old.txt", "renamed.txt", "other.txt")
    ]
    rows = MagicMock()
    rows.all.return_value = grants
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = rows

    response = await workspace_route.rename_entry(
        RenameEntryRequest(path="old.txt", name="renamed.txt"),
        _user(),
        db,
        scope=FileScope.SESSION,
        session_id=session_id,
    )

    assert response["entry"]["path"] == "renamed.txt"
    assert [call.args[0] for call in db.delete.await_args_list] == grants[:2]
    assert (root / "files" / "renamed.txt").read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize(
    "svg",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.com/x.png"/></svg>',
    ],
)
def test_svg_preview_rejects_active_and_external_content(svg: bytes) -> None:
    with pytest.raises(ValueError, match="unsafeSvg"):
        workspace_route._validate_svg(svg)

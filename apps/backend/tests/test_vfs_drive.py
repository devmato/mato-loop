import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.integrations.microsoft365 import client, storage
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.settings import IntegrationInstance, IntegrationSettings


@pytest.fixture
def mount(monkeypatch):
    instance = IntegrationInstance(
        name="Work", owner_id=uuid4(), credential_id=uuid4(),
        integration_type="microsoft365", adapter_type="microsoft_graph",
        config={
            "client_id": str(uuid4()), "tenant_id": str(uuid4()), "user_scoped": True,
            "read_files": True, "write_files": True, "file_folders": ["Shared"],
        },
    )
    settings = IntegrationSettings(instances=[instance])
    monkeypatch.setattr(storage, "load_effective_integrations", AsyncMock(return_value=settings))
    monkeypatch.setattr(storage, "access_token", AsyncMock(return_value="fixture"))
    items = {
        "/me/drive/root": {
            "id": "root-id", "name": "root", "root": {}, "folder": {},
            "parentReference": {"driveId": "work"},
        },
        "/me/drive/root:/Shared/Base": {
            "id": "base-id", "name": "Base", "folder": {},
            "parentReference": {"driveId": "work", "path": "/drive/root:/Shared"},
        },
        "/me/drive/root:/Shared/Base/a": {
            "id": "file-id", "name": "a", "file": {}, "size": 3, "eTag": '"v1"',
            "parentReference": {"driveId": "work", "path": "/drive/root:/Shared/Base"},
        },
    }
    file = items["/me/drive/root:/Shared/Base/a"]
    items["/me/drive/items/file-id"] = file
    changes = []

    async def request(method, url, **kwargs):
        path = url.removeprefix(client.GRAPH_BASE)
        if method == "GET":
            return (200, items[path]) if path in items else (404, {})
        changes.append((method, path, kwargs))
        return 200, file

    monkeypatch.setattr(client, "request_json", request)
    monkeypatch.setattr(client.GraphClient, "download_drive_item", AsyncMock(return_value=b"old"))
    drive = storage.DriveStorage(None, instance.owner_id, instance.id, "/Shared/Base")
    return drive, settings, file, changes


@pytest.mark.parametrize("path", [".", "../a", "/a", "x//a", "x\\a", "x/./a"])
async def test_drive_rejects_root_mutation_and_noncanonical_paths(mount, path):
    drive, _, _, changes = mount
    with pytest.raises(RootFileError):
        await drive.delete(path, recursive=True)
    assert not changes


@pytest.mark.parametrize("change", ["owner", "scope", "readonly", "remote", "outside", "other_drive"])
async def test_drive_revalidates_current_access_and_graph_target(mount, change):
    drive, settings, file, changes = mount
    instance = settings.instances[0]
    if change == "owner":
        instance.owner_id = uuid4()
    elif change == "scope":
        instance.config["file_folders"] = ["Shared/Base2"]
    elif change == "readonly":
        instance.config["write_files"] = False
    elif change == "remote":
        file["remoteItem"] = {}
    elif change == "outside":
        file["parentReference"]["path"] = "/drive/root:/Shared/Other"
    else:
        file["parentReference"]["driveId"] = "other"
    with pytest.raises(RootFileError):
        await drive.delete("a", recursive=False)
    assert not changes


async def test_drive_replacement_requires_hash_and_conditional_upload(mount):
    drive, _, _, changes = mount
    for expected in (None, "0" * 64):
        with pytest.raises(RootFileError):
            await drive.write("a", b"new", expected)
    await drive.write("a", b"new", hashlib.sha256(b"old").hexdigest())
    assert [(method, path, kw["headers"]["If-Match"]) for method, path, kw in changes] == [
        ("PUT", "/me/drive/items/file-id/content", '"v1"'),
    ]


async def test_drive_approval_binds_path_and_connection(mount):
    drive, settings, _, changes = mount
    context = SimpleNamespace(
        session=SimpleNamespace(user_id=drive.user_id),
        current_integrations=AsyncMock(return_value=settings),
        ask=AsyncMock(return_value=PermissionDecision.ALLOW),
    )
    for path in ("a", "b"):
        assert await drive.authorize(context, path, write=True)
    first, second = [call.args[0] for call in context.ask.await_args_list]
    assert first.capability == "onedrive.write" and first.policy_integration_id == drive.integration_id
    assert first.session_grants != second.session_grants
    settings.instances[0].credential_id = uuid4()
    with pytest.raises(RootFileError, match="connection changed"):
        await drive.delete("a", recursive=False)
    assert not changes


async def test_drive_grants_do_not_survive_remount_at_same_path(mount):
    drive, settings, _, _ = mount
    context = SimpleNamespace(
        session=SimpleNamespace(user_id=drive.user_id),
        current_integrations=AsyncMock(return_value=settings),
        ask=AsyncMock(return_value=PermissionDecision.ALLOW),
    )
    for binding in ("a" * 64, "b" * 64):
        drive.expected_binding = binding
        await drive.authorize(context, "a", write=False)
    first, second = [call.args[0] for call in context.ask.await_args_list]
    assert first.session_grants != second.session_grants


async def test_drive_edit_rechecks_read_after_write_approval(mount):
    from mato_loop_backend.files.vfs import VFS, StorageSettings
    from mato_loop_backend.files.vfs_tools import _authorize
    from mato_loop_backend.settings import InstanceLimits

    drive, settings, _, _ = mount
    store = StorageSettings(provider="onedrive", integration_id=drive.integration_id,
                            folder=drive.folder, drive_binding="a" * 64)
    vfs = VFS(None, drive.user_id, store, InstanceLimits())
    vfs.recheck = AsyncMock()
    read_allowed = True

    async def decide(request, *, check_only=False):
        nonlocal read_allowed
        if request.capability == "onedrive.write" and not check_only:
            read_allowed = False
        if request.capability == "onedrive.read" and not read_allowed:
            return PermissionDecision.DENY
        return PermissionDecision.ALLOW

    context = SimpleNamespace(
        session=SimpleNamespace(user_id=drive.user_id),
        current_integrations=AsyncMock(return_value=settings),
        ask=decide, ask_handler=decide,
    )
    assert not await _authorize(vfs, context, "edit_file", (await vfs.resolve("/a"), "write", "Bearbeiten"))

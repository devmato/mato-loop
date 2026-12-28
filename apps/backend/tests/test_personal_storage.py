import asyncio
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest

from mato_loop_backend.files.personal import PersonalStorage, user_storage_usage
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.files.storage import SessionStorage


async def test_personal_files_are_owner_bound_without_a_session(tmp_path: Path) -> None:
    storage = SessionStorage(tmp_path / "sessions")
    first = PersonalStorage(storage, uuid4(), 3)
    second = PersonalStorage(storage, uuid4(), 3)
    await first.write("note", b"one")
    assert (await second.list("."))["entries"] == []
    await second.write("note", b"two")
    with pytest.raises(RootFileError) as traversal:
        await second.read(f"../{first.user_id}/note", 3)
    assert traversal.value.code == "file.invalidPath"
    with pytest.raises(RootFileError) as oversized:
        await first.read("note", 2)
    assert oversized.value.code == "file.tooLarge"
    assert await first.read("note", 3) == b"one"
    assert not storage.sessions_dir.exists()


@pytest.mark.parametrize("boundary", ["personal", "owner", "folder"])
async def test_personal_storage_rejects_directory_symlinks(tmp_path: Path, boundary: str) -> None:
    files = PersonalStorage(SessionStorage(tmp_path / "sessions"), uuid4(), None)
    personal = tmp_path / "personal"
    owner = personal / str(files.user_id)
    link = {"personal": personal, "owner": owner, "folder": owner / "folder"}[boundary]
    link.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    target = outside / (owner / "folder").relative_to(link)
    target.mkdir(parents=True)
    (target / "note").write_bytes(b"outside")
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(RootFileError) as read:
        await files.read("folder/note", 10)
    assert read.value.code == "file.symlinkForbidden"
    with pytest.raises(RootFileError):
        await files.write("folder/new", b"data")
    assert not (target / "new").exists()


async def test_create_move_and_stale_replacement_do_not_overwrite(tmp_path: Path) -> None:
    files = PersonalStorage(SessionStorage(tmp_path / "sessions"), uuid4(), None)
    await files.mkdir("folder")
    await files.write("folder/a", b"old")
    await files.write("b", b"other")
    with pytest.raises(RootFileError) as create:
        await files.write("folder/a", b"new")
    assert create.value.code == "file.pathAlreadyExists"
    with pytest.raises(RootFileError) as move:
        await files.move("b", "folder/a")
    assert move.value.code == "file.pathAlreadyExists"
    digest = hashlib.sha256(b"old").hexdigest()
    await files.write("folder/a", b"new", expected=digest)
    with pytest.raises(RootFileError) as stale:
        await files.write("folder/a", b"stale", expected=digest)
    assert stale.value.code == "file.changed"
    assert await files.read("folder/a", 3) == b"new"
    assert (await files.list("folder"))["entries"] == [await files.stat("folder/a")]
    await files.move("b", "folder/b")
    await files.delete("folder", recursive=True)
    assert (await files.list("."))["entries"] == []


async def test_concurrent_personal_writes_share_session_quota(tmp_path: Path) -> None:
    storage = SessionStorage(tmp_path / "sessions")
    user, session = uuid4(), uuid4()
    storage.register_owner(session, user)
    (storage.provision(session) / "files" / "note").write_bytes(b"abc")
    outcomes = await asyncio.gather(
        PersonalStorage(storage, user, 4).write("a", b"1"),
        PersonalStorage(storage, user, 4).write("b", b"2"),
        return_exceptions=True,
    )
    assert [error.code for error in outcomes if isinstance(error, RootFileError)] == [
        "file.userQuotaExceeded"
    ]
    assert user_storage_usage(storage, user) == 4

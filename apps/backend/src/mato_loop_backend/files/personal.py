from __future__ import annotations

import asyncio
import errno
import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from io import BytesIO
from typing import BinaryIO
from uuid import UUID

from mato_loop_backend.files.adapters import entry, page
from mato_loop_backend.files.service import (
    RootFileError,
    RootFileService,
    _delete_at,
    _directory_descriptor,
    _open_regular_file,
    _publish_upload,
    _rename_at,
    _stage_upload,
)
from mato_loop_backend.files.storage import SessionStorage, SessionStorageError


@contextmanager
def _locked(storage: SessionStorage) -> Iterator[None]:
    # Share the session quota lock in the worker thread, never across an await.
    try:
        with storage.lock:
            yield
    except FileExistsError as exc:
        raise RootFileError("file.pathAlreadyExists", "Destination path already exists") from exc
    except FileNotFoundError as exc:
        raise RootFileError("file.pathNotFound", "Path not found") from exc
    except PermissionError as exc:
        raise RootFileError("file.accessDenied", "File access denied") from exc
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
            raise RootFileError("file.storageFull", "Storage is full") from exc
        if exc.errno == errno.ENAMETOOLONG:
            raise RootFileError("file.invalidPath", "Path is too long") from exc
        raise RootFileError("file.unavailable", "File is unavailable") from exc
    except SessionStorageError as exc:
        raise RootFileError("file.unavailable", "Storage is unavailable") from exc


def user_storage_usage(
    storage: SessionStorage, user_id: UUID, *, include_reservations: bool = False
) -> int:
    """Count the owner's personal files, session files and revision storage together."""
    with _locked(storage):
        total = PersonalStorage(storage, user_id, None)._usage()
        for path in storage.user_session_roots(user_id):
            service = RootFileService(
                UUID(path.name),
                session_storage=storage,
                project_id=None if path.parent == storage.sessions_dir else UUID(path.parents[1].name),
            )
            total += service._session_usage()
            if include_reservations:
                total += sum(
                    index.get("run", {}).get("reserveBytes", 0)
                    for _, index in service._revision_indexes()
                )
        return total


class PersonalStorage:
    """Backend-managed owner files, independent of sessions and revision history."""

    def __init__(self, storage: SessionStorage, user_id: UUID, quota_bytes: int | None) -> None:
        if not isinstance(user_id, UUID):
            raise TypeError("user_id must be supplied by the host as a UUID")
        self.storage = storage
        self.user_id = user_id
        self.quota_bytes = quota_bytes
        self._anchor = storage.sessions_dir.parent
        self._root = ("personal", str(user_id))

    def _prepare(self, *, create: bool) -> bool:
        for index, name in enumerate(self._root):
            with _directory_descriptor(self._anchor, self._root[:index], RootFileError) as fd:
                if create:
                    with suppress(FileExistsError):
                        os.mkdir(name, 0o700, dir_fd=fd)
                try:
                    mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    return False
                if stat.S_ISLNK(mode):
                    raise RootFileError("file.symlinkForbidden", "Symlinks are not followed")
                if not stat.S_ISDIR(mode):
                    raise RootFileError("file.unavailable", "Invalid storage directory")
        return True

    def purge_owner(self) -> None:
        """Only called after the owning account has been permanently deleted."""
        with _locked(self.storage):
            if self._prepare(create=False):
                with _directory_descriptor(self._anchor, self._root[:-1], RootFileError) as fd:
                    _delete_at(fd, self._root[-1], recursive=True, error=RootFileError)

    def _usage(self) -> int:
        if not self._prepare(create=False):
            return 0
        total = 0
        pending = [self._root]
        while pending:
            parts = pending.pop()
            with _directory_descriptor(self._anchor, parts, RootFileError) as fd:
                for name in os.listdir(fd):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append((*parts, name))
                    else:
                        total += info.st_size
        return total

    @contextmanager
    def _parent(self, path: str, *, create_root: bool = False) -> Iterator[tuple[int, str]]:
        parts = RootFileService._parts(path)
        if not parts:
            raise RootFileError("file.rootMutationForbidden", "A file root is immutable")
        if create_root:
            self._prepare(create=True)
        with _directory_descriptor(self._anchor, self._root + parts[:-1], RootFileError) as fd:
            yield fd, parts[-1]

    async def stat(self, path: str) -> dict:
        return await asyncio.to_thread(self._stat, path)

    def _stat(self, path: str) -> dict:
        with _locked(self.storage):
            if path == '.':
                self._prepare(create=False)
                return entry(path, 'directory', None, None)
            if '/' not in path and not self._prepare(create=False):
                raise RootFileError('file.pathNotFound', 'Path not found')
            with self._parent(path) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    return entry(path, 'directory', None, info.st_mtime)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise RootFileError('file.unsupportedType', 'Not a regular file')
                return entry(path, 'file', info.st_size, info.st_mtime)

    async def list(self, path: str, offset: int = 0, limit: int = 1000) -> dict:
        return page(await asyncio.to_thread(self._entries, path), offset, limit)

    def _entries(self, path: str) -> list[dict]:
        parts = RootFileService._parts(path)
        result = []
        with _locked(self.storage):
            if not parts and not self._prepare(create=False):
                return []
            with _directory_descriptor(self._anchor, self._root + parts, RootFileError) as fd:
                for name in os.listdir(fd):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    directory = stat.S_ISDIR(info.st_mode)
                    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                        continue
                    result.append(entry('/'.join((*parts, name)), 'directory' if directory else 'file',
                                        None if directory else info.st_size, info.st_mtime))
        return sorted(result, key=lambda item: (item["kind"], item["name"].casefold()))

    @contextmanager
    def _open(self, path: str) -> Iterator[BinaryIO]:
        parts = RootFileService._parts(path)
        if not parts:
            raise RootFileError("file.notAFile", "Target is not a regular file")
        with _open_regular_file(self._anchor, self._root + parts, RootFileError) as handle:
            if os.fstat(handle.fileno()).st_nlink != 1:
                raise RootFileError("file.unsupportedType", "Hard links are not supported")
            yield handle

    async def read(self, path: str, limit: int) -> bytes:
        return await asyncio.to_thread(self._read, path, limit)

    def _read(self, path: str, limit: int) -> bytes:
        with _locked(self.storage):
            if not self._prepare(create=False):
                raise RootFileError("file.fileNotFound", "File not found")
            with self._open(path) as handle:
                if limit < 0 or os.fstat(handle.fileno()).st_size > limit:
                    raise RootFileError("file.tooLarge", "File is too large")
                data = handle.read(limit + 1)
                if len(data) > limit:
                    raise RootFileError("file.tooLarge", "File is too large")
                return data

    async def write(self, path: str, data: bytes, expected: str | None = None) -> None:
        await asyncio.to_thread(self._write, path, data, expected)

    def _write(self, path: str, data: bytes, expected: str | None) -> None:
        with _locked(self.storage), self._parent(path, create_root=expected is None) as (fd, name):
            try:
                current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                current = None
            if expected is None and current is not None:
                raise RootFileError("file.pathAlreadyExists", "Destination path already exists")
            if expected is not None and current is None:
                raise RootFileError("file.changed", "File changed since it was read")
            growth = len(data) - (current.st_size if current else 0)
            if self.quota_bytes is not None and growth > 0:
                used = user_storage_usage(self.storage, self.user_id, include_reservations=True)
                if used + growth > self.quota_bytes:
                    raise RootFileError("file.userQuotaExceeded", "User storage limit has been reached")
            temporary, _ = _stage_upload(fd, name, BytesIO(data), max_bytes=len(data))
            if expected is None:
                _publish_upload(fd, temporary, name)
                return
            try:
                with self._open(path) as handle:
                    opened = os.fstat(handle.fileno())
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                latest = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (
                    digest != expected
                    or not os.path.samestat(opened, latest)
                    or current.st_ctime_ns != latest.st_ctime_ns
                ):
                    raise RootFileError("file.changed", "File changed since it was read")
                os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=fd)

    async def mkdir(self, path: str) -> None:
        await asyncio.to_thread(self._mkdir, path)

    def _mkdir(self, path: str) -> None:
        with _locked(self.storage), self._parent(path, create_root=True) as (fd, name):
            os.mkdir(name, mode=0o700, dir_fd=fd)
            os.fsync(fd)

    async def delete(self, path: str, recursive: bool) -> None:
        await asyncio.to_thread(self._delete, path, recursive)

    def _delete(self, path: str, recursive: bool) -> None:
        with _locked(self.storage), self._parent(path) as (fd, name):
            if stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                raise RootFileError("file.symlinkForbidden", "Symlinks cannot be deleted")
            _delete_at(fd, name, recursive=recursive, error=RootFileError)

    async def move(self, source: str, destination: str) -> None:
        await asyncio.to_thread(self._move, source, destination)

    def _move(self, source: str, destination: str) -> None:
        with (
            _locked(self.storage),
            self._parent(source) as (src, name),
            self._parent(destination) as (dst, target),
        ):
            if destination.startswith(source + "/"):
                raise RootFileError("file.invalidDestination", "Destination is inside the source")
            _rename_at(src, name, target, RootFileError, destination_descriptor=dst)

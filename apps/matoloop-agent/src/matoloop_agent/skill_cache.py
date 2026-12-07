"""Immutable skill versions and active-run leases in the session cache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import tempfile
import unicodedata
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from .errors import AgentError
from .protocol import SkillCachePrepareArguments
from .windows_paths import absolute as portable_path

MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 256
MAX_DIRECTORIES = MAX_FILES * 2
MAX_EXECUTABLE_METADATA_BYTES = 1024 * 1024
WINDOWS_EXECUTABLES = ".executables"
SKILL_DIRECTORY = ".skill-packages"
CACHE_LOCK = "session-cache.lock"
_TEMPORARY_PREFIXES = (".stage-", ".evicted-")
type RunKey = tuple[str, str, str]
type SkillLeases = dict[Path, tuple[int, set[RunKey]]]


def _is_link(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def check_skill_mutation(data_dir: Path, path: str, *, subtree: bool = False) -> None:
    """Keep managed writes out of the cache, including destructive operations on ancestors."""
    protected = (data_dir / "session-cache" / SKILL_DIRECTORY, data_dir / CACHE_LOCK)

    def components(value: Path) -> tuple[str, ...]:
        # Also cover case/normalization aliases on case-insensitive filesystems.
        return tuple(unicodedata.normalize("NFC", part).casefold() for part in value.parts)

    target = Path(path)
    candidates = (target, target.resolve()) if os.name == "nt" else (target,)
    for candidate in candidates:
        parts = components(candidate)
        for root in protected:
            reserved = components(root)
            if parts[: len(reserved)] == reserved or (subtree and reserved[: len(parts)] == parts):
                raise AgentError("path.accessDenied", "The skill cache is managed by the Agent")


@contextmanager
def claim_session_cache(data_dir: Path) -> Iterator[None]:
    """Only one live Agent may own leases for a data directory at a time."""
    lock = data_dir / CACHE_LOCK
    with suppress(FileNotFoundError):
        if _is_link(lock.lstat()):
            raise AgentError("cache.invalidPath", "Cache lock is a link")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise AgentError("cache.invalidPath", "Cache lock is not a regular file")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise AgentError("cache.busy", "Another Agent process is using the cache") from exc
        yield
    finally:
        os.close(fd)


def skill_directory(cache_root: Path, *, create: bool = False) -> Path:
    directory = cache_root / SKILL_DIRECTORY
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    metadata = directory.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
        raise AgentError("cache.invalidPath", "Skill cache directory is unavailable")
    return directory


def _directory_info(path: Path) -> os.stat_result:
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
        raise AgentError("cache.invalidPath", "Skill package directory is unavailable")
    return metadata


def _package_files(
    path: Path, *, verify_readonly: bool = False
) -> Iterator[tuple[Path, os.stat_result]]:
    def reject_writable(metadata: os.stat_result) -> None:
        writable = stat.S_IWRITE if os.name == "nt" else 0o222
        if verify_readonly and metadata.st_mode & writable:
            raise AgentError("cache.invalidContent", "Cached skill entries must be read-only")

    if verify_readonly and os.name != "nt":
        reject_writable(path.lstat())
    pending = [path]
    directories = 0
    files = 0
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            found = False
            for entry in entries:
                found = True
                metadata = entry.stat(follow_symlinks=False)
                if _is_link(metadata):
                    raise AgentError("cache.invalidContent", "Skill package contains a link")
                child = Path(entry.path)
                if stat.S_ISDIR(metadata.st_mode):
                    if os.name != "nt":
                        reject_writable(metadata)
                    directories += 1
                    if directories > MAX_DIRECTORIES + 1:
                        raise AgentError(
                            "cache.invalidContent", "Too many cached skill directories"
                        )
                    pending.append(child)
                elif stat.S_ISREG(metadata.st_mode):
                    reject_writable(metadata)
                    files += 1
                    if files > MAX_FILES + 1:
                        raise AgentError("cache.invalidContent", "Too many cached skill files")
                    yield child, metadata
                else:
                    raise AgentError("cache.invalidContent", "Invalid cached skill entry")
            if not found:
                raise AgentError("cache.invalidContent", "Unexpected empty skill directory")


def _verify_revision(package: Path, name: str, revision: str) -> int:
    """Hash the extracted content using the backend's SkillPackage.revision format."""
    files = {}
    executables: set[str] = set()
    size = 0
    marker = package / WINDOWS_EXECUTABLES
    root = package / name
    _directory_info(root)
    for path, metadata in _package_files(package, verify_readonly=True):
        size += max(1, metadata.st_size)
        if os.name == "nt" and path == marker:
            with path.open("rb") as handle:
                raw = handle.read(MAX_EXECUTABLE_METADATA_BYTES + 1)
            if len(raw) > MAX_EXECUTABLE_METADATA_BYTES:
                raise AgentError("cache.invalidContent", "Skill metadata exceeds its limit")
            executables = set(raw.decode("utf-8").split("\n"))
        else:
            relative = path.relative_to(root).as_posix()
            files[relative] = (path, metadata)
    if "SKILL.md" not in files or len(files) > MAX_FILES or not executables <= files.keys():
        raise AgentError("cache.invalidContent", "Invalid cached skill file set")

    digest = hashlib.sha256()
    remaining = MAX_BYTES
    for relative, (path, metadata) in sorted(files.items()):
        if metadata.st_size > remaining:
            raise AgentError("cache.invalidContent", "Cached skill files exceed their limit")
        executable = relative in executables if os.name == "nt" else bool(metadata.st_mode & 0o111)
        digest.update(json.dumps([relative, executable, metadata.st_size]).encode() + b"\0")
        with path.open("rb") as handle:
            data = handle.read(metadata.st_size + 1)
        if len(data) != metadata.st_size:
            raise AgentError("cache.invalidContent", "Cached skill file size changed")
        digest.update(data)
        remaining -= len(data)
    if digest.hexdigest() != revision:
        raise AgentError("cache.invalidContent", "Skill package does not match its revision")
    return size


async def _finish_cache_step(function, *args):
    # Keep the caller's lock and staging file until the worker stops, even on cancellation.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


def _remove_tree(path: Path) -> None:
    def remove_readonly(function, name, error):
        if os.name != "nt" or not isinstance(error, PermissionError):
            raise error
        metadata = os.lstat(name)
        if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode):
            raise error
        os.chmod(name, stat.S_IWRITE)
        function(name)

    if os.name != "nt":
        path.chmod(0o700)
        for directory, names, _ in os.walk(path, followlinks=False):
            for name in names:
                child = Path(directory) / name
                if not child.is_symlink():
                    child.chmod(0o700)
    shutil.rmtree(path, onexc=remove_readonly)


def evict_skill_package(path: Path) -> None:
    # Unpublish the complete tree before changing its modes or deleting any files.
    retired = path.with_name(f".evicted-{uuid4().hex}")
    path.rename(retired)
    _remove_tree(retired)


def skill_cache_entries(cache_root: Path, leases: SkillLeases) -> Iterator[tuple[float, int, Path]]:
    try:
        directory = skill_directory(cache_root)
    except FileNotFoundError:
        return
    for path in directory.iterdir():
        metadata = path.lstat()
        if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
            # A local process may have replaced a package root. Never follow it.
            if path not in leases:
                (path.rmdir if path.is_junction() else path.unlink)()
            continue
        if path.name.startswith(_TEMPORARY_PREFIXES):
            _remove_tree(path)
        elif path in leases:
            yield metadata.st_mtime, leases[path][0], path
        else:
            try:
                size = sum(max(1, info.st_size) for _, info in _package_files(path))
            except (OSError, AgentError):
                evict_skill_package(path)
                continue
            yield metadata.st_mtime, size, path


class SkillCache:
    def __init__(self, cache, *, backend_url: str = ""):
        self.cache = cache
        self.backend_url = backend_url
        self.run_locks: WeakValueDictionary[RunKey, asyncio.Lock] = WeakValueDictionary()
        self.package_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def _package_name(self, arguments: SkillCachePrepareArguments, backend_id: str) -> str:
        # The authenticated Agent ID is owner-bound within its paired backend.
        return hashlib.sha256(
            json.dumps(
                (
                    self.backend_url,
                    backend_id,
                    arguments.revision,
                    arguments.sha256,
                    arguments.name,
                    arguments.size,
                )
            ).encode()
        ).hexdigest()

    async def prepare(
        self, arguments: SkillCachePrepareArguments, backend_id: str, transfer
    ) -> dict:
        run = (backend_id, arguments.session_id, arguments.run_id)
        package = self._package_name(arguments, backend_id)
        # Coalesce downloads of the same version without delaying cleanup for unrelated runs.
        async with (
            self.run_locks.setdefault(run, asyncio.Lock()),
            self.package_locks.setdefault(package, asyncio.Lock()),
        ):
            reused = await _finish_cache_step(self._reuse, package, arguments, run)
            if reused is not None:
                return {"path": reused.as_posix()}
            archive = await transfer.download(
                arguments.transfer,
                self.cache.staging,
                expected_size=arguments.size,
                expected_sha256=arguments.sha256,
            )
            try:
                path = await _finish_cache_step(
                    self._publish, archive, package, arguments.name, arguments.revision, run
                )
                return {"path": path.as_posix()}
            finally:
                archive.unlink(missing_ok=True)

    def _admit(self, package: Path, size: int, run: RunKey) -> None:
        leases = self.cache.skill_leases
        if (
            package not in leases
            and size + sum(n for n, _ in leases.values()) > self.cache.max_bytes
        ):
            raise AgentError("operation.tooLarge", "Active skills exceed the session cache limit")
        leases.setdefault(package, (size, set()))[1].add(run)

    def _reuse(
        self, package: str, arguments: SkillCachePrepareArguments, run: RunKey
    ) -> Path | None:
        with self.cache.lock:
            self.cache._verify_root()
            target = self.cache.root / SKILL_DIRECTORY / package
            try:
                skill_directory(self.cache.root)
                metadata = target.lstat()
            except FileNotFoundError:
                if target in self.cache.skill_leases:
                    raise AgentError(
                        "cache.invalidContent", "An active skill package is missing"
                    ) from None
                return None
            try:
                if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
                    raise AgentError("cache.invalidContent", "Invalid cached skill root")
                size = _verify_revision(target, arguments.name, arguments.revision)
            except (OSError, ValueError, AgentError) as exc:
                if target in self.cache.skill_leases:
                    raise AgentError(
                        "cache.invalidContent", "An active skill package has changed"
                    ) from exc
                if not stat.S_ISDIR(metadata.st_mode) or _is_link(metadata):
                    (target.rmdir if target.is_junction() else target.unlink)()
                else:
                    evict_skill_package(target)
                return None
            self._admit(target, size, run)
            return target / arguments.name

    def _publish(self, archive: Path, package: str, name: str, revision: str, run: RunKey) -> Path:
        with self.cache.lock:
            self.cache._verify_root()
            directory = skill_directory(self.cache.root, create=True)
            temporary = Path(tempfile.mkdtemp(prefix=".stage-", dir=directory))
            target = directory / package
            try:
                self._extract(archive, temporary, name)
                size = _verify_revision(temporary, name, revision)
                self._admit(temporary, size, run)
                temporary.rename(target)
                self.cache.skill_leases[target] = self.cache.skill_leases.pop(temporary)
                try:
                    self.cache.evict()
                except BaseException:
                    del self.cache.skill_leases[target]
                    evict_skill_package(target)
                    raise
                return target / name
            except OSError as exc:
                raise AgentError(
                    "cache.invalidContent", "Skill package could not be published"
                ) from exc
            finally:
                self.cache.skill_leases.pop(temporary, None)
                if temporary.exists():
                    _remove_tree(temporary)

    @staticmethod
    def _extract(archive: Path, temporary: Path, name: str) -> None:
        try:
            total = 0
            seen: set[str] = set()
            executables = []
            directories = {temporary}
            with zipfile.ZipFile(archive) as source:
                entries = source.infolist()
                if len(entries) > MAX_FILES:
                    raise AgentError("operation.tooLarge", "Skill contains too many files")
                for entry in entries:
                    # Check portable reserved names as well as traversal before touching disk.
                    portable_path(f"C:/{entry.orig_filename}")
                    parts = entry.filename.split("/")
                    mode = entry.external_attr >> 16
                    if (
                        len(parts) < 2
                        or len(parts) > 18
                        or parts[0] != name
                        or entry.filename.casefold() in seen
                        or stat.S_IFMT(mode) not in {0, stat.S_IFREG}
                        or entry.flag_bits & 1
                    ):
                        raise AgentError("cache.invalidContent", "Invalid skill archive path")
                    seen.add(entry.filename.casefold())
                    if mode & 0o111:
                        executables.append("/".join(parts[1:]))
                    target = temporary.joinpath(*parts)
                    directories.update(temporary.joinpath(*parts[:i]) for i in range(1, len(parts)))
                    if len(directories) > MAX_DIRECTORIES + 1:
                        raise AgentError(
                            "operation.tooLarge", "Skill contains too many directories"
                        )
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with source.open(entry) as incoming, target.open("xb") as outgoing:
                        while chunk := incoming.read(min(64 * 1024, MAX_BYTES - total + 1)):
                            total += len(chunk)
                            if total > MAX_BYTES:
                                raise AgentError(
                                    "operation.tooLarge", "Skill package exceeds its limit"
                                )
                            outgoing.write(chunk)
                    target.chmod(0o500 if mode & 0o111 and os.name != "nt" else 0o400)
            if os.name == "nt":
                if executables:
                    marker = temporary / WINDOWS_EXECUTABLES
                    marker.write_bytes("\n".join(executables).encode("utf-8"))
                    marker.chmod(0o400)
            else:
                for directory in directories:
                    directory.chmod(0o500)
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
            raise AgentError("cache.invalidContent", "Skill package could not be prepared") from exc

    async def release(self, backend_id: str, session_id: str, run_id: str) -> dict:
        async with self.run_locks.setdefault((backend_id, session_id, run_id), asyncio.Lock()):
            await _finish_cache_step(self._release, backend_id, session_id, run_id)
        return {}

    def _release(self, backend_id: str, session_id: str, run_id: str) -> None:
        with self.cache.lock:
            leases = self.cache.skill_leases
            for path, (_, runs) in list(leases.items()):
                runs.discard((backend_id, session_id, run_id))
                if not runs:
                    del leases[path]
            self.cache.evict()

    def disconnect(self) -> None:
        with self.cache.lock:
            self.cache.skill_leases.clear()

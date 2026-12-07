"""Bounded, verified sparse session cache in the private Agent data directory."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from . import windows_handles as handles
from .errors import AgentError
from .protocol import ArtifactDescriptor
from .skill_cache import SKILL_DIRECTORY, SkillLeases, evict_skill_package, skill_cache_entries


class WindowsCache:
    def __init__(self, data_dir: Path, max_bytes: int) -> None:
        self.root = data_dir / "session-cache"
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise AgentError("cache.invalidPath", "Cache root is a reparse point")
        self.staging = data_dir / "transfers"
        self.max_bytes = max_bytes
        self.lock = threading.RLock()
        self.skill_leases: SkillLeases = {}

    def _path(self, artifact: ArtifactDescriptor) -> Path:
        parts = (artifact.backend_id, artifact.session_id, *artifact.path.split("/"))
        if (
            any(not p or p in {".", ".."} or any(c in p for c in "/\\:") for p in parts)
            or artifact.backend_id.rstrip(" .").casefold() == SKILL_DIRECTORY
        ):
            raise AgentError("cache.invalidDescriptor", "Invalid cache identity")
        path = self.root
        for part in parts[:-1]:
            path = path / part
            if (
                path.exists()
                and path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise AgentError("cache.invalidPath", "Cache path is a link")
        return path / parts[-1]

    def _check(self, artifact: ArtifactDescriptor) -> bool:
        path = self._path(artifact)
        if path.exists() and path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise AgentError("cache.invalidPath", "Cache file is a link")
        if not path.is_file():
            return False
        with path.open("rb") as handle:
            valid = (
                path.stat().st_size == artifact.size
                and hashlib.file_digest(handle, "sha256").hexdigest() == artifact.sha256
            )
        if not valid:
            path.unlink()
        return valid

    async def ensure(self, artifact, transfer, client) -> dict:
        if await asyncio.to_thread(self._check, artifact):
            return {"cached": True, "size": artifact.size, "sha256": artifact.sha256}
        temporary = await client.download(
            transfer, self.staging, expected_size=artifact.size, expected_sha256=artifact.sha256
        )
        try:
            await asyncio.to_thread(self._store_path, artifact, temporary)
        finally:
            temporary.unlink(missing_ok=True)
        return {"cached": False, "size": artifact.size, "sha256": artifact.sha256}

    def _store_path(self, artifact, source: Path) -> None:
        with source.open("rb") as handle:
            self.store(artifact, handle)

    def store(self, artifact, source: BinaryIO) -> dict:
        with self.lock:
            path = self._path(artifact)
            if path.is_symlink():
                raise AgentError("cache.invalidPath", "Cache file is a link")
            digest = hashlib.sha256()
            size = 0
            with handles.directory(path.parent.as_posix(), create=True, write=True) as parent:
                with handles.staged_file(parent, path.name, replace=True) as created:
                    with handles.stream(created, "wb") as destination:
                        while chunk := source.read(1024 * 1024):
                            size += len(chunk)
                            if size > artifact.size:
                                raise AgentError(
                                    "cache.invalidContent", "Cache content exceeds its size"
                                )
                            digest.update(chunk)
                            destination.write(chunk)
                        destination.flush()
                        os.fsync(destination.fileno())
                    if size != artifact.size or digest.hexdigest() != artifact.sha256:
                        raise AgentError("cache.invalidContent", "Cache content failed validation")
            self.evict()
            return {"size": size, "sha256": artifact.sha256}

    @contextmanager
    def open_export(self, artifact) -> Iterator[tuple[BinaryIO, int, str]]:
        if not self._check(artifact):
            raise AgentError("cache.notFound", "Cached file is unavailable")
        with self._path(artifact).open("rb") as handle:
            yield handle, artifact.size, artifact.sha256

    def _verify_root(self) -> None:
        with handles.directory(self.root.as_posix()):
            pass

    def evict(self) -> int:
        with self.lock:
            self._verify_root()
            packages = list(skill_cache_entries(self.root, self.skill_leases))
            package_paths = {path for _, _, path in packages}
            files = list(packages)
            for directory, names, filenames in os.walk(self.root, followlinks=False):
                base = Path(directory)
                names[:] = [
                    name
                    for name in names
                    if not (base == self.root and name.casefold() == SKILL_DIRECTORY)
                    and not (
                        (base / name).lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    )
                ]
                for name in filenames:
                    path = Path(directory) / name
                    if path.is_file() and not path.is_symlink():
                        metadata = path.stat()
                        files.append((metadata.st_mtime, metadata.st_size, path))
            total = sum(size for _, size, _ in files)
            removed = 0
            for _, size, path in sorted(files):
                if total <= self.max_bytes:
                    break
                if path in self.skill_leases:
                    continue
                if path in package_paths:
                    evict_skill_package(path)
                else:
                    path.unlink(missing_ok=True)
                total -= size
                removed += 1
            return removed

    def clear(self) -> int:
        with self.lock:
            if self.skill_leases:
                raise AgentError("cache.busy", "Active skills are using the cache")
            self._verify_root()
            count = 0
            for _, _, path in list(skill_cache_entries(self.root, self.skill_leases)):
                evict_skill_package(path)
                count += 1
            for child in self.root.iterdir():
                if child.is_dir() and not child.is_symlink():
                    count += sum(len(files) for _, _, files in os.walk(child))
                    shutil.rmtree(child)
                else:
                    child.unlink()
                    count += 1
            return count

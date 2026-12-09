"""Bounded Windows search without external command-line dependencies."""

from __future__ import annotations

import asyncio
import fnmatch
import json
import re
import stat
import time
from pathlib import Path

from . import windows_handles as handles
from .errors import AgentError
from .filesystem_windows import WindowsFilesystem
from .grep_result import GREP_TIMEOUT_SECONDS, MAX_GREP_BYTES, match_preview
from .windows_paths import absolute, native


class WindowsSearch:
    def __init__(self, filesystem: WindowsFilesystem) -> None:
        self.filesystem = filesystem

    def _files(self, path: str, *, deadline: float | None = None):
        metadata = self.filesystem.stat(path)
        if metadata["kind"] == "file":
            yield Path(native(path)), path, metadata["size"]
            return
        if metadata["kind"] != "directory":
            raise AgentError("path.unsupportedType", "Search requires a file or directory")
        visited = 0

        def traverse(directory: int, wire: str):
            nonlocal visited
            for name, attributes, size, _ in handles.names(directory):
                if deadline is not None and time.monotonic() >= deadline:
                    raise AgentError("operation.timedOut", "Search timed out")
                visited += 1
                if visited > self.filesystem.max_entries:
                    raise AgentError("operation.tooLarge", "Search exceeds the entry limit")
                candidate = f"{wire.rstrip('/')}/{name}"
                try:
                    absolute(candidate)
                except ValueError:
                    continue
                if name.startswith(".") or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                    with handles.child(directory, name, directory=True) as child:
                        yield from traverse(child, candidate)
                else:
                    yield Path(native(candidate)), candidate, size

        with handles.directory(path) as root:
            yield from traverse(root, path)

    async def glob(self, path: str, pattern: str) -> dict:
        return await asyncio.to_thread(self._glob, path, pattern)

    def _glob(self, path: str, pattern: str) -> dict:
        matches = []
        for candidate, wire, _size in self._files(path):
            relative = wire[len(path.rstrip("/")) + 1 :]
            if fnmatch.fnmatchcase(relative, pattern) or fnmatch.fnmatchcase(
                candidate.name, pattern
            ):
                matches.append(wire)
                if len(matches) >= 100:
                    return {"paths": sorted(matches), "truncated": True}
        return {"paths": sorted(matches), "truncated": False}

    async def grep(
        self,
        path: str,
        pattern: str,
        include: str | None,
        *,
        literal: bool = False,
        case_sensitive: bool = True,
        limit: int = 100,
    ) -> dict:
        return await asyncio.to_thread(
            self._grep, path, pattern, include, literal, case_sensitive, limit
        )

    def _grep(
        self,
        path: str,
        pattern: str,
        include: str | None,
        literal: bool,
        case_sensitive: bool,
        limit: int,
    ) -> dict:
        deadline = time.monotonic() + GREP_TIMEOUT_SECONDS
        try:
            matcher = re.compile(
                re.escape(pattern) if literal else pattern, 0 if case_sensitive else re.IGNORECASE
            )
        except re.error as exc:
            raise AgentError.invalid_arguments(
                "Use a valid regular expression.", field="pattern", reason="invalid_format"
            ) from exc
        matches = []
        truncated = False
        response_bytes = 32
        response_limit = min(MAX_GREP_BYTES, self.filesystem.max_response_bytes)
        try:
            for candidate, wire, size in self._files(path, deadline=deadline):
                if include and wire != path and not fnmatch.fnmatchcase(candidate.name, include):
                    continue
                if size > self.filesystem.max_file_bytes:
                    truncated = True
                    continue
                try:
                    data = self.filesystem._read_bytes(wire, self.filesystem.max_file_bytes)
                    if b"\0" in data:
                        continue
                    lines = data.decode("utf-8").splitlines()
                except (UnicodeError, AgentError):
                    continue
                for number, line in enumerate(lines, 1):
                    if time.monotonic() >= deadline:
                        raise AgentError("operation.timedOut", "Search timed out")
                    if match := matcher.search(line):
                        hit = {
                            "path": wire,
                            "line": number,
                            "text": match_preview(line, match.start()),
                        }
                        response_bytes += len(json.dumps(hit, ensure_ascii=False).encode()) + 1
                        if len(matches) >= limit or response_bytes > response_limit:
                            return {"matches": matches, "truncated": True}
                        matches.append(hit)
                        truncated |= hit["text"] != line
        except AgentError as exc:
            if exc.code != "operation.tooLarge":
                raise
            truncated = True
        return {"matches": matches, "truncated": truncated}

"""Bounded Windows search without external command-line dependencies."""

from __future__ import annotations

import asyncio
import fnmatch
import re
import stat
import time
from pathlib import Path

from . import windows_handles as handles
from .errors import AgentError
from .filesystem_windows import WindowsFilesystem
from .grep_result import GREP_TIMEOUT_SECONDS, GrepResult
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
        output_mode: str = "content",
        context: int = 0,
    ) -> dict:
        return await asyncio.to_thread(
            self._grep, path, pattern, include, literal, case_sensitive, limit, output_mode, context
        )

    def _grep(
        self,
        path: str,
        pattern: str,
        include: str | None,
        literal: bool,
        case_sensitive: bool,
        limit: int,
        output_mode: str,
        context: int,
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
        results = GrepResult(output_mode, limit, context, self.filesystem.max_response_bytes)
        if ".git" in path.casefold().split("/"):
            return results.finish()
        truncated = False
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
                count = last_hit = emitted = 0
                for number, line in enumerate(lines, 1):
                    if time.monotonic() >= deadline:
                        raise AgentError("operation.timedOut", "Search timed out")
                    match = matcher.search(line)
                    if output_mode != "content":
                        if match:
                            count += 1
                            if output_mode == "files_with_matches":
                                break
                        continue
                    if match:
                        for n in range(max(emitted + 1, number - context), number):
                            if results.add_line(wire, n, lines[n - 1], None):
                                return results.finish(True)
                        last_hit = number
                    elif not last_hit or number > last_hit + context:
                        continue
                    if results.add_line(wire, number, line, match.start() if match else None):
                        return results.finish(True)
                    emitted = number
                if count and results.add_file(wire, count):
                    return results.finish(True)
        except AgentError as exc:
            if exc.code != "operation.tooLarge":
                raise
            truncated = True
        return results.finish(truncated)

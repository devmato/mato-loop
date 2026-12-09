from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from .errors import AgentError
from .filesystem import Filesystem, _parts, _path
from .grep_result import GREP_TIMEOUT_SECONDS, MAX_GREP_BYTES, MAX_MATCH_TEXT, match_preview
from .posix_process import descriptor_argv, descriptor_cwd

MAX_RESULTS = 100
MAX_RECORD_BYTES = 256 * 1024
MAX_STDERR_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
SEARCH_TIMEOUT_SECONDS = 10


class FilesystemSearch:
    def __init__(self, filesystem: Filesystem) -> None:
        self.filesystem = filesystem
        managed = (
            filesystem.data_directory.parent / "tools/bin/rg" if sys.platform == "darwin" else None
        )
        self.executable = self._find_ripgrep(managed)

    @staticmethod
    def _find_ripgrep(managed: Path | None = None) -> Path | None:
        sidecar = Path(sys.executable).absolute().parent / "rg"
        system = shutil.which("rg")
        for candidate in (managed, sidecar, Path(system) if system else None):
            if candidate is None:
                continue
            try:
                resolved = candidate.resolve(strict=True)
                metadata = resolved.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(metadata.st_mode) and os.access(resolved, os.X_OK):
                return resolved
        return None

    def _cwd(self, path: str) -> tuple[str, int]:
        parts = _parts(path)
        with self.filesystem._root_fd() as root_fd:
            directory_fd = self.filesystem._open_dir(root_fd, parts)
        return descriptor_cwd(directory_fd), directory_fd

    @staticmethod
    def _path(value: str) -> str | None:
        while value.startswith("./"):
            value = value[2:]
        path = PurePosixPath(value)
        if (
            not value
            or len(value) > 1000
            or path.is_absolute()
            or any(part in {"", ".", "..", ".git"} for part in path.parts)
        ):
            return None
        return path.as_posix()

    @staticmethod
    def _result_path(base: tuple[str, ...], path: str) -> str | None:
        relative = PurePosixPath(path)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in path.split("/")):
            return None
        result = _path((*base, *relative.parts))
        return result if len(result) <= 4096 else None

    async def glob(self, path: str, pattern: str) -> dict:
        base = _parts(path)
        if ".git" in base:
            return {"paths": [], "truncated": False}
        paths: list[str] = []
        response_bytes = 32

        def consume(record: bytes) -> bool:
            nonlocal response_bytes
            try:
                path = self._path(record.decode("utf-8"))
            except UnicodeDecodeError:
                return False
            if path is None or any(part.startswith(".") for part in PurePosixPath(path).parts):
                return False
            result = self._result_path(base, path)
            if result is None:
                return False
            if len(paths) >= MAX_RESULTS:
                return True
            size = len(json.dumps(result, ensure_ascii=False).encode("utf-8")) + 1
            if response_bytes + size > self.filesystem.max_response_bytes:
                return True
            paths.append(result)
            response_bytes += size
            return False

        return_code, truncated = await self._run(
            path,
            [
                "--no-config",
                "--files",
                "--null",
                "--no-require-git",
                "--no-follow",
                "--type-clear",
                "matoloop",
                "--type-add",
                f"matoloop:{pattern}",
                "--type",
                "matoloop",
                "--glob",
                "!.git",
                "--glob",
                "!.git/**",
            ],
            b"\0",
            consume,
        )
        if return_code not in {0, 1} and not truncated:
            raise AgentError("operation.failed", "Glob search failed")
        paths.sort()
        return {"paths": paths, "truncated": truncated}

    async def grep(
        self,
        path: str,
        pattern: str,
        include: str | None,
        *,
        literal: bool = False,
        case_sensitive: bool = True,
        limit: int = MAX_RESULTS,
    ) -> dict:
        base = _parts(path)
        if ".git" in base:
            return {"matches": [], "truncated": False}
        kind = self.filesystem.stat(path)["kind"]
        if kind not in {"file", "directory"}:
            raise AgentError("path.unsupportedType", "Search requires a regular file or directory")
        is_file = kind == "file"
        matches: list[dict[str, str | int]] = []
        response_bytes = 32
        response_limit = min(MAX_GREP_BYTES, self.filesystem.max_response_bytes)
        text_clipped = False
        binary = False
        file_ended = False

        def mark_clipped() -> None:
            nonlocal text_clipped
            text_clipped = True

        def consume(record: bytes) -> bool:
            nonlocal response_bytes, text_clipped, binary, file_ended
            try:
                message = json.loads(record)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AgentError("operation.failed", "Invalid ripgrep output") from exc
            data = message.get("data", {})
            if is_file and message.get("type") == "end":
                file_ended = True
                binary |= data.get("binary_offset") is not None
            if message.get("type") != "match":
                return False
            path_data = data.get("path", {})
            lines_data = data.get("lines", {})
            result_path = self._path(path_data.get("text", ""))
            text = lines_data.get("text")
            line = data.get("line_number")
            if not isinstance(text, str) or not isinstance(line, int) or line < 1:
                return False
            result = (
                path if is_file else self._result_path(base, result_path) if result_path else None
            )
            if result is None:
                return False
            if "\0" in text:
                if is_file:
                    binary = True
                return False
            if len(matches) >= limit:
                return True
            text = text.rstrip("\r\n")
            offset = 0
            if len(text) > MAX_MATCH_TEXT and (submatches := data.get("submatches")):
                # Ripgrep offsets count UTF-8 bytes, not Python characters.
                offset = len(text.encode()[: submatches[0]["start"]].decode(errors="ignore"))
            match = {
                "path": result,
                "line": line,
                "text": match_preview(text, offset),
            }
            size = len(json.dumps(match, ensure_ascii=False).encode("utf-8")) + 1
            if response_bytes + size > response_limit:
                return True
            matches.append(match)
            response_bytes += size
            text_clipped |= len(text) > MAX_MATCH_TEXT
            return False

        arguments = [
            "--no-config",
            "--json",
            "--no-require-git",
            "--no-follow",
            "--binary" if is_file else "--no-binary",
            "--glob",
            "!.*",
            "--glob",
            "!**/.*",
            "--glob",
            "!**/.*/**",
        ]
        if literal:
            arguments.append("--fixed-strings")
        if not case_sensitive:
            arguments.append("--ignore-case")
        if include is not None and not is_file:
            arguments += [
                "--type-clear",
                "matoloop",
                "--type-add",
                f"matoloop:{include}",
                "--type",
                "matoloop",
            ]
        arguments += [
            "--glob",
            "!.git",
            "--glob",
            "!.git/**",
            "--regexp",
            pattern,
            "-" if is_file else ".",
        ]
        if is_file:
            # Open once with no-follow and regular-file validation; never reopen the filename in rg.
            parent = _path(base[:-1])
            deadline = asyncio.get_running_loop().time() + GREP_TIMEOUT_SECONDS
            with self.filesystem._parent(path) as (parent_fd, name, _parts_value):
                fd, _metadata = self.filesystem._open_regular(parent_fd, name)
            try:
                return_code, truncated = await self._run(
                    parent,
                    arguments,
                    b"\n",
                    consume,
                    input_fd=fd,
                    on_oversized_record=mark_clipped,
                    deadline=deadline,
                )
                # If output stopped early, check for binary data without emitting matches.
                if truncated and not file_ended and matches and not binary:
                    os.lseek(fd, 0, os.SEEK_SET)
                    code, _ = await self._run(
                        parent,
                        ["--no-config", "--text", "--quiet", "-e", r"\x00", "-"],
                        b"\n",
                        lambda _: False,
                        input_fd=fd,
                        deadline=deadline,
                    )
                    if code not in {0, 1}:
                        raise AgentError("operation.failed", "Binary search check failed")
                    binary = code == 0
            finally:
                os.close(fd)
        else:
            return_code, truncated = await self._run(
                path, arguments, b"\n", consume, on_oversized_record=mark_clipped
            )
        if return_code == 2 and not truncated:
            raise AgentError.invalid_arguments(
                "Use a valid ripgrep regular expression and include glob.",
                field="pattern",
                reason="invalid_format",
            )
        if return_code not in {0, 1} and not truncated:
            raise AgentError("operation.failed", "Grep search failed")
        if binary:
            return {"matches": [], "truncated": False}
        matches.sort(key=lambda match: (match["path"], match["line"]))
        return {"matches": matches, "truncated": truncated or text_clipped}

    async def _run(
        self,
        path: str,
        arguments: list[str],
        delimiter: bytes,
        consume: Callable[[bytes], bool],
        *,
        input_fd: int | None = None,
        on_oversized_record: Callable[[], None] | None = None,
        deadline: float | None = None,
    ) -> tuple[int, bool]:
        if self.executable is None:
            raise AgentError("operation.unsupported", "Ripgrep is unavailable")
        cwd, cwd_fd = self._cwd(path)
        try:
            process = await asyncio.create_subprocess_exec(
                *descriptor_argv([os.fspath(self.executable), *arguments], cwd_fd),
                cwd=cwd,
                env={"LANG": os.environ.get("LANG", "C.UTF-8")},
                stdin=input_fd if input_fd is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_RECORD_BYTES,
                start_new_session=True,
                pass_fds=(cwd_fd,),
            )
        except OSError as exc:
            raise AgentError("operation.failed", "Ripgrep could not be started") from exc
        finally:
            os.close(cwd_fd)

        async def drain_stderr() -> bool:
            total = 0
            while chunk := await process.stderr.read(16 * 1024):
                total += len(chunk)
            return total > MAX_STDERR_BYTES

        async def read_stdout() -> bool:
            total = 0
            discarding = False
            while True:
                try:
                    record = await process.stdout.readuntil(delimiter)
                except asyncio.LimitOverrunError as exc:
                    if on_oversized_record is None:
                        raise AgentError(
                            "operation.tooLarge", "Search record is too large"
                        ) from exc
                    on_oversized_record()
                    await process.stdout.readexactly(exc.consumed)
                    total += exc.consumed
                    discarding = True
                    if total >= MAX_OUTPUT_BYTES:
                        return True
                    continue
                except asyncio.IncompleteReadError as exc:
                    if total + len(exc.partial) > MAX_OUTPUT_BYTES:
                        if on_oversized_record is not None:
                            return True
                        raise AgentError(
                            "operation.tooLarge", "Search output is too large"
                        ) from exc
                    return discarding or bool(exc.partial and consume(exc.partial))
                total += len(record)
                if total > MAX_OUTPUT_BYTES:
                    if on_oversized_record is not None:
                        return True
                    raise AgentError("operation.tooLarge", "Search output is too large")
                if not discarding and len(record) > 1 and consume(record[:-1]):
                    return True
                discarding = False

        async def stop() -> None:
            # A paused stdout pipe may prevent wait() from finishing until drained.
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            while await process.stdout.read(16 * 1024):
                pass
            await process.wait()

        stderr_task = asyncio.create_task(drain_stderr())
        try:
            timeout = (
                GREP_TIMEOUT_SECONDS if on_oversized_record is not None else SEARCH_TIMEOUT_SECONDS
            )
            if deadline is None:
                deadline = asyncio.get_running_loop().time() + timeout
            async with asyncio.timeout_at(deadline):
                truncated = await read_stdout()
                if truncated:
                    await stop()
                else:
                    await process.wait()
                if await stderr_task:
                    if on_oversized_record is None:
                        raise AgentError("operation.tooLarge", "Search error output is too large")
                    on_oversized_record()
        except TimeoutError as exc:
            await stop()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise AgentError("operation.timedOut", "Search timed out") from exc
        except BaseException:
            await stop()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise
        return process.returncode, truncated

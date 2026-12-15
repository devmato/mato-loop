from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import Callable
from pathlib import PurePosixPath

from mato_loop_backend.files.service import FileRoot, RootFileError, RootFileService

MAX_SEARCH_RESULTS = 100
MAX_MATCH_TEXT = 2_000
_MAX_RECORD_BYTES = 256 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_MAX_GREP_BYTES = 50 * 1024
_SEARCH_TIMEOUT_SECONDS = 10
_GREP_TIMEOUT_SECONDS = 30


class RootFileSearch:
    def __init__(self, root_files: RootFileService) -> None:
        self.root_files = root_files
        self.executable = shutil.which("rg")

    @staticmethod
    def _path(base: tuple[str, ...], value: str) -> str | None:
        while value.startswith("./"):
            value = value[2:]
        path = PurePosixPath(value)
        if (
            not value
            or path.is_absolute()
            or any(part in {"", ".", "..", ".git"} for part in path.parts)
        ):
            return None
        combined = (*base, *path.parts)
        result = "/".join(combined)
        return result if len(result) <= 1_000 else None

    async def glob(self, root: FileRoot | str, path: str, pattern: str) -> dict:
        base = self.root_files.path_parts(path)
        if ".git" in base:
            return {"paths": [], "truncated": False}
        paths: list[str] = []

        def consume(record: bytes) -> bool:
            try:
                result = self._path(base, record.decode("utf-8"))
            except UnicodeDecodeError:
                return False
            if result is None or any(
                part.startswith(".") for part in PurePosixPath(result).parts[len(base) :]
            ):
                return False
            if len(paths) >= MAX_SEARCH_RESULTS:
                return True
            paths.append(result)
            return False

        return_code, truncated = await self._run(
            root,
            path,
            [
                "--no-config",
                "--files",
                "--null",
                "--no-require-git",
                "--no-follow",
                f"--glob={pattern}",
                "--glob=!.git",
                "--glob=!.git/**",
                ".",
            ],
            b"\0",
            consume,
        )
        if return_code not in {0, 1} and not truncated:
            raise RootFileError("tool.executionFailed", "Glob search failed")
        paths.sort()
        return {"paths": paths, "truncated": truncated}

    async def grep(
        self,
        root: FileRoot | str,
        path: str,
        pattern: str,
        include: str | None,
        *,
        literal: bool = False,
        case_sensitive: bool = True,
        limit: int = MAX_SEARCH_RESULTS,
        output_mode: str = "content",
        context: int = 0,
    ) -> dict:
        base = self.root_files.path_parts(path)
        key = {"content": "matches", "files_with_matches": "paths", "count": "counts"}[output_mode]
        if ".git" in base:
            return {key: [], "truncated": False}
        is_file = self.root_files.path_kind(root, path) == "file"
        matches = []
        hits = 0
        response_bytes = 32
        text_clipped = False
        binary = False
        file_ended = False

        def mark_clipped() -> None:
            nonlocal text_clipped
            text_clipped = True

        def consume(record: bytes) -> bool:
            nonlocal response_bytes, text_clipped, binary, file_ended, hits
            try:
                message = json.loads(record)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RootFileError("tool.executionFailed", "Invalid ripgrep output") from exc
            data = message.get("data", {})
            kind = message.get("type")
            if kind == "end":
                if is_file:
                    file_ended = True
                    binary |= data.get("binary_offset") is not None
                if output_mode == "content" or data.get("binary_offset") is not None:
                    return False
                # Count completed files, not submatches or a clipped page of matching lines.
                count = data["stats"]["matched_lines"]
                result = path if is_file else self._path(base, data.get("path", {}).get("text", ""))
                if result is None or not count:
                    return False
                row = result if key == "paths" else {"path": result, "count": count}
                response_bytes += len(json.dumps(row, ensure_ascii=False).encode()) + 1
                if len(matches) >= limit or response_bytes > _MAX_GREP_BYTES:
                    return True
                matches.append(row)
                return False
            if output_mode != "content" or kind not in {"match", "context"}:
                return False
            result = path if is_file else self._path(base, data.get("path", {}).get("text", ""))
            text = data.get("lines", {}).get("text")
            line = data.get("line_number")
            if result is None or not isinstance(text, str) or not isinstance(line, int) or line < 1:
                text_clipped = True
                return False
            if "\0" in text:
                if is_file:
                    binary = True
                return False
            if len(matches) >= MAX_SEARCH_RESULTS or (kind == "match" and hits >= limit):
                return True
            text = text.rstrip("\r\n")
            offset = 0
            if len(text) > MAX_MATCH_TEXT and (submatches := data.get("submatches")):
                offset = len(text.encode()[:submatches[0]["start"]].decode(errors="ignore"))
            start = max(0, min(offset - MAX_MATCH_TEXT // 2, len(text) - MAX_MATCH_TEXT))
            match = {"path": result, "line": line, "text": text[start : start + MAX_MATCH_TEXT]}
            if kind == "context":
                match["context"] = True
            else:
                hits += 1
            size = len(json.dumps(match, ensure_ascii=False).encode()) + 1
            if response_bytes + size > _MAX_GREP_BYTES:
                return True
            matches.append(match)
            response_bytes += size
            text_clipped |= len(text) > MAX_MATCH_TEXT
            return False

        arguments = [
            "--no-config",
            "--json",
            "--hidden",
            "--no-require-git",
            "--no-follow",
            "--no-binary",
        ]
        if context:
            arguments.append(f"--context={context}")
        if literal:
            arguments.append("--fixed-strings")
        if not case_sensitive:
            arguments.append("--ignore-case")
        if include is not None and not is_file:
            arguments.append(f"--glob={include}")
        arguments += ["--glob=!.git", "--glob=!.git/**"]
        if is_file:
            arguments += ["--binary", "--", pattern, "-"]
            parent = "/".join(base[:-1]) or "."
            deadline = asyncio.get_running_loop().time() + _GREP_TIMEOUT_SECONDS
            with self.root_files.open_file(root, path) as handle:
                return_code, truncated = await self._run(
                    root, parent, arguments, b"\n", consume,
                    input_fd=handle.fileno(), on_oversized_record=mark_clipped, deadline=deadline,
                )
                # If output stopped early, check for binary data without emitting matches.
                if truncated and not file_ended and matches and not binary:
                    handle.seek(0)
                    code, _ = await self._run(
                        root, parent, ["--no-config", "--text", "--quiet", "-e", r"\x00", "-"],
                        b"\n", lambda _: False, input_fd=handle.fileno(), deadline=deadline,
                    )
                    if code not in {0, 1}:
                        raise RootFileError("tool.executionFailed", "Binary search check failed")
                    binary = code == 0
        else:
            arguments += ["--", pattern, "."]
            return_code, truncated = await self._run(
                root, path, arguments, b"\n", consume, on_oversized_record=mark_clipped
            )
        if return_code == 2 and not truncated:
            raise RootFileError("tool.invalidArguments", "Invalid grep pattern", field="pattern", params={"reason": "invalid_format", "hint": "Use a valid ripgrep regular expression and include glob."})
        if return_code not in {0, 1} and not truncated:
            raise RootFileError("tool.executionFailed", "Grep search failed")
        if binary:
            return {key: [], "truncated": False}
        if context and (truncated or text_clipped):
            # A limit can cut off a match after its leading context has already arrived.
            nearby = {(m["path"], n) for m in matches if not m.get("context")
                      for n in range(m["line"] - context, m["line"] + context + 1)}
            matches = [m for m in matches if (m["path"], m["line"]) in nearby]
        if key == "paths":
            matches.sort()
        else:
            matches.sort(key=lambda match: (match["path"], match.get("line", 0)))
        return {key: matches, "truncated": truncated or text_clipped}

    async def _run(
        self,
        root: FileRoot | str,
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
            raise RootFileError("tool.unavailable", "Ripgrep is unavailable")
        with self.root_files.open_directory_descriptor(root, path) as directory_fd:
            try:
                process = await asyncio.create_subprocess_exec(
                    self.executable,
                    *arguments,
                    cwd=f"/proc/self/fd/{directory_fd}",
                    env={"LANG": os.environ.get("LANG", "C.UTF-8")},
                    stdin=input_fd if input_fd is not None else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=_MAX_RECORD_BYTES,
                    start_new_session=True,
                    pass_fds=(directory_fd,),
                )
            except OSError as exc:
                raise RootFileError("tool.executionFailed", "Ripgrep could not be started") from exc

        async def drain_stderr() -> bool:
            total = 0
            while chunk := await process.stderr.read(16 * 1024):
                total += len(chunk)
            return total > _MAX_STDERR_BYTES

        async def read_stdout() -> bool:
            total = 0
            discarding = False
            while True:
                try:
                    record = await process.stdout.readuntil(delimiter)
                except asyncio.LimitOverrunError as exc:
                    if on_oversized_record is None:
                        raise RootFileError("file.operationTooLarge", "Search record is too large") from exc
                    on_oversized_record()
                    await process.stdout.readexactly(exc.consumed)
                    total += exc.consumed
                    if total >= _MAX_OUTPUT_BYTES:
                        return True
                    discarding = True
                    continue
                except asyncio.IncompleteReadError as exc:
                    if total + len(exc.partial) > _MAX_OUTPUT_BYTES:
                        if on_oversized_record is not None:
                            return True
                        raise RootFileError("file.operationTooLarge", "Search output is too large") from exc
                    return discarding or bool(exc.partial and consume(exc.partial))
                total += len(record)
                if total > _MAX_OUTPUT_BYTES:
                    if on_oversized_record is not None:
                        return True
                    raise RootFileError("file.operationTooLarge", "Search output is too large")
                if not discarding and len(record) > 1 and consume(record[:-1]):
                    return True
                discarding = False

        async def stop() -> None:
            # A paused stdout pipe can prevent wait() from finishing until drained.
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
            timeout = _GREP_TIMEOUT_SECONDS if on_oversized_record is not None else _SEARCH_TIMEOUT_SECONDS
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
                        raise RootFileError("file.operationTooLarge", "Search error output is too large")
                    on_oversized_record()
        except TimeoutError as exc:
            await stop()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise RootFileError("tool.executionFailed", "Search timed out") from exc
        except BaseException:
            await stop()
            await asyncio.gather(stderr_task, return_exceptions=True)
            raise
        return process.returncode, truncated

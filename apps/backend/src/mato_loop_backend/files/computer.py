"""Storage operations on one authorized computer, using canonical absolute paths."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from io import BytesIO
from typing import BinaryIO

from mato_loop_backend.execution.client import (
    ExecutionClient,
    ExecutionClientError,
    ExecutionResult,
    WorkspaceDeleteResult,
    WorkspaceEntry,
    WorkspaceListResult,
    WorkspacePathResult,
    WorkspaceReadResult,
    WorkspaceStatResult,
    WorkspaceWriteResult,
)
from mato_loop_backend.execution.paths import is_absolute_path
from mato_loop_backend.files.adapters import entry


def _path(path: str, *, mutation: bool = False) -> str:
    if not is_absolute_path(path):
        raise ExecutionClientError("file.invalidPath")
    if mutation and path.endswith("/"):
        raise ExecutionClientError("file.rootMutationForbidden")
    return path


def _entry(item: WorkspaceEntry | WorkspaceStatResult) -> dict:
    return entry(item.path, item.kind, item.size, item.modified_at)


class ComputerStorage:
    def __init__(
        self,
        client: ExecutionClient,
        before_request: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.client = client
        self.before_request = before_request

    async def _ready(self) -> ExecutionClient:
        if self.before_request:
            await self.before_request()
        return self.client

    async def _call[T: ExecutionResult](
        self, operation: str, path: str, model: type[T], *, destination: str | None = None,
        **options: object,
    ) -> T:
        mutation = operation not in {"filesystem.list", "filesystem.stat", "filesystem.read"}
        arguments = {"path": _path(path, mutation=mutation), **options}
        if destination is not None:
            arguments["destination"] = _path(destination, mutation=True)
        result = await (await self._ready()).request(operation, arguments, model)
        if not isinstance(result, model):
            raise ExecutionClientError("executionAgent.protocolError")
        if isinstance(result, WorkspacePathResult) and result.path != (destination or path):
            raise ExecutionClientError("executionAgent.protocolError")
        return result

    async def list(self, path: str, offset: int = 0, limit: int = 1_000) -> dict:
        result = await self._call(
            "filesystem.list", path, WorkspaceListResult, offset=offset, limit=limit
        )
        count = len(result.entries)
        if (
            count > limit
            or (result.has_more and not count)
            or result.next_offset != (offset + count if result.has_more else None)
        ):
            raise ExecutionClientError("executionAgent.protocolError")
        prefix = path.rstrip("/") + "/"
        for item in result.entries:
            if item.path != prefix + item.name:
                raise ExecutionClientError("executionAgent.protocolError")
        return {
            "entries": [_entry(item) for item in result.entries],
            "hasMore": result.has_more,
            "nextOffset": result.next_offset,
        }

    async def stat(self, path: str) -> dict:
        return _entry(await self._call("filesystem.stat", path, WorkspaceStatResult))

    async def read(self, path: str, limit: int) -> bytes:
        data = await (await self._ready()).read_bytes(_path(path), limit=limit)
        if not isinstance(data, bytes) or len(data) > limit:
            raise ExecutionClientError("executionAgent.protocolError")
        return data

    async def open_stream(self, path: str, limit: int) -> BinaryIO:
        return await (await self._ready()).open_export(_path(path), limit=limit)

    async def create_stream(self, path: str, source: BinaryIO, limit: int) -> dict:
        client = await self._ready()
        result = await client.write_bytes(_path(path, mutation=True), source, limit=limit)
        return entry(result.path, 'file', result.size, None)

    async def write(self, path: str, data: bytes, expected: str | None = None) -> None:
        if expected is None:
            await self.create_stream(path, BytesIO(data), len(data))
            return
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ExecutionClientError("file.invalidEncoding") from exc
        result = await self._call(
            "filesystem.write", path, WorkspaceWriteResult, content=content, expectedSha256=expected
        )
        if result.size != len(data) or result.sha256 != hashlib.sha256(data).hexdigest():
            raise ExecutionClientError("executionAgent.protocolError")

    async def mkdir(self, path: str, *, parents: bool = False) -> None:
        await self._call("filesystem.mkdir", path, WorkspacePathResult, parents=parents)

    async def delete(self, path: str, recursive: bool) -> None:
        await self._call("filesystem.delete", path, WorkspaceDeleteResult, recursive=recursive)

    async def move(self, source: str, destination: str) -> None:
        await self._call("filesystem.move", source, WorkspacePathResult, destination=destination)

    async def rename(self, source: str, destination: str) -> None:
        await self._call("filesystem.rename", source, WorkspacePathResult, destination=destination)

    async def copy(self, source: str, destination: str) -> None:
        await self._call("filesystem.copy", source, WorkspacePathResult, destination=destination)

    async def upsert(self, path: str, content: str) -> WorkspaceWriteResult:
        return await self._call("filesystem.upsert", path, WorkspaceWriteResult, content=content)

    async def edit(self, path: str, old: str, new: str, replace_all: bool) -> WorkspaceWriteResult:
        return await self._call(
            "filesystem.edit", path, WorkspaceWriteResult,
            oldText=old, newText=new, replaceAll=replace_all,
        )

    async def read_text(self, path: str, offset: int, limit: int) -> WorkspaceReadResult:
        return await self._call(
            "filesystem.read", path, WorkspaceReadResult,
            offset=offset, limit=limit, maxLineLength=2_000,
        )

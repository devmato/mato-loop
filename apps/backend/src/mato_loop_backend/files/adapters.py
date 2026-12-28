"""Storage operations on resolved, authorized paths. Mount selection lives outside adapters."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import BytesIO
from typing import BinaryIO, Protocol, runtime_checkable

from anyio import CancelScope

from mato_loop_backend.files.service import FileRoot, RootFileError, RootFileService, edit_text


class StorageAdapter(Protocol):
    """Byte transfers are bounded. Write creates exclusively or checks the supplied SHA-256."""

    async def list(self, path: str, offset: int = 0, limit: int = 1000) -> dict: ...
    async def stat(self, path: str) -> dict: ...
    async def read(self, path: str, limit: int) -> bytes: ...
    async def write(self, path: str, data: bytes, expected: str | None = None) -> None: ...
    async def mkdir(self, path: str) -> None: ...
    async def delete(self, path: str, recursive: bool) -> None: ...
    async def move(self, source: str, destination: str) -> None: ...


@runtime_checkable
class StreamingStorage(Protocol):
    async def open_stream(self, path: str, limit: int) -> BinaryIO: ...
    async def create_stream(self, path: str, source: BinaryIO, limit: int) -> dict: ...


async def copy_file(
    source: StorageAdapter, path: str, destination: StorageAdapter, target: str, limit: int,
    *, before_write: Callable[[], Awaitable[None]] | None = None,
) -> dict | None:
    """Copy exclusively without buffering large native transfers in memory."""
    if isinstance(source, StreamingStorage) and isinstance(destination, StreamingStorage):
        with await source.open_stream(path, limit) as handle:
            if before_write:
                await before_write()
            return await destination.create_stream(target, handle, limit)
    data = await source.read(path, limit)
    if len(data) > limit:
        raise RootFileError('file.tooLarge', 'File exceeds the transfer limit')
    if before_write:
        await before_write()
    await destination.write(target, data)
    return None


def entry(path: str, kind: str, size: int | None, modified: float | None) -> dict:
    return dict(name=path.rsplit('/', 1)[-1], path=path, kind=kind, size=size,
                modifiedAt=modified, hasChildren=kind == 'directory')


def page(items: list[dict], offset: int, limit: int) -> dict:
    end = offset + limit
    more = end < len(items)
    return dict(entries=items[offset:end], hasMore=more, nextOffset=end if more else None)


async def mutate_text(
    store: StorageAdapter, path: str, limit: int, *, content: str | None = None,
    edit: tuple[str, str] | None = None, replace_all: bool = False,
    recheck: Callable[[], Awaitable[None]] | None = None,
) -> tuple[int, str]:
    """Optimistic fallback for providers without atomic upsert or edit."""
    try:
        original = await store.read(path, limit)
    except RootFileError as exc:
        if edit is not None or exc.code not in {'file.fileNotFound', 'file.pathNotFound'}:
            raise
        expected = None
    else:
        expected = hashlib.sha256(original).hexdigest()
        if edit is not None:
            content = edit_text(original, *edit, replace_all)
    assert content is not None
    data = content.encode()
    if len(data) > limit:
        raise RootFileError('file.tooLarge', 'File is too large')
    if b'\0' in data:
        raise RootFileError('file.invalidEncoding', 'File is not editable UTF-8 text')
    if recheck:
        await recheck()
    await store.write(path, data, expected)
    return len(data), hashlib.sha256(data).hexdigest()


@dataclass(slots=True)
class SessionStorageAdapter:
    """Fixed local mount. RootFileService retains ownership of locks, quotas and revisions."""

    files: RootFileService

    async def list(self, path: str, offset: int = 0, limit: int = 1000) -> dict:
        result = await asyncio.to_thread(self.files.list_entries, FileRoot.SESSION, path, offset=offset, limit=limit)
        return dict(entries=[entry(e.path, e.kind, e.size, e.modified_at) for e in result.entries],
                    hasMore=result.has_more, nextOffset=result.next_offset)

    async def stat(self, path: str) -> dict:
        item = await asyncio.to_thread(self.files.stat_entry, FileRoot.SESSION, path)
        return entry(item.path, item.kind, item.size, item.modified_at)

    async def read(self, path: str, limit: int) -> bytes:
        return await asyncio.to_thread(self.files.read_bytes, FileRoot.SESSION, path, limit=limit)

    async def open_stream(self, path: str, limit: int) -> BinaryIO:
        return await asyncio.to_thread(self.files.open_file, FileRoot.SESSION, path)

    async def create_stream(self, path: str, source: BinaryIO, limit: int) -> dict:
        # The caller owns the stream. Never close it while the worker is reading.
        copying = asyncio.create_task(asyncio.to_thread(
            self.files.create_file, FileRoot.SESSION, path, source, max_bytes=limit,
        ))
        try:
            item = await asyncio.shield(copying)
        except asyncio.CancelledError:
            while not copying.done():
                try:
                    with CancelScope(shield=True):
                        await asyncio.shield(copying)
                except asyncio.CancelledError:
                    continue
            copying.result()
            raise
        return entry(item.path, item.kind, item.size, item.modified_at)

    async def write(self, path: str, data: bytes, expected: str | None = None) -> None:
        if expected is None:
            await self.create_stream(path, BytesIO(data), len(data))
        else:
            await asyncio.to_thread(self.files.replace_text_file, FileRoot.SESSION, path, data.decode(), expected)

    async def mkdir(self, path: str) -> None:
        await asyncio.to_thread(self.files.create_directory, FileRoot.SESSION, path)

    async def delete(self, path: str, recursive: bool) -> None:
        await asyncio.to_thread(self.files.delete_path, FileRoot.SESSION, path, recursive=recursive)

    async def move(self, source: str, destination: str) -> None:
        await asyncio.to_thread(self.files.move_path, FileRoot.SESSION, source, FileRoot.SESSION, destination)

    async def copy(self, source: str, destination: str) -> None:
        await asyncio.to_thread(self.files.copy_path, FileRoot.SESSION, source, FileRoot.SESSION, destination)

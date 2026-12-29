from __future__ import annotations

import base64
import hashlib
import os
import stat
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import httpx

from .copy_progress import CHUNK_SIZE, CopyProgress
from .errors import AgentError
from .protocol import TransferSpec


class TransferClient:
    def __init__(
        self,
        *,
        max_bytes: int,
        backend_url: str,
        access_key: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        backend = urlsplit(backend_url)
        scheme = "https" if backend.scheme == "wss" else "http"
        self._origin = (scheme, backend.netloc)
        prefix = backend.path[: -len("/execution-agents/connect")]
        self._path_prefix = f"{prefix}/workspace/transfers/"
        self._access_key = access_key
        self._client = client
        self._owns_client = client is None

    def _validated_url(self, url: str) -> str:
        parsed = urlsplit(url)
        ticket = parsed.path.removeprefix(self._path_prefix)
        try:
            valid_ticket = str(UUID(ticket)) == ticket.lower()
        except ValueError:
            valid_ticket = False
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not parsed.path.startswith(self._path_prefix)
            or "/" in ticket
            or not valid_ticket
        ):
            raise AgentError("transfer.invalidUrl", "Transfer URL is outside the backend route")
        return urlunsplit((*self._origin, parsed.path, "", ""))

    def _headers(self, ticket: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._access_key}",
            "X-Mato-Transfer-Token": ticket,
        }

    def set_access_key(self, access_key: str) -> None:
        self._access_key = access_key

    async def __aenter__(self) -> TransferClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False)
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False)
        return self._client

    async def download(
        self,
        transfer: TransferSpec,
        directory: Path,
        *,
        expected_size: int,
        expected_sha256: str,
    ) -> Path:
        progress = CopyProgress(self.max_bytes)
        progress.start(expected_size)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        metadata = directory.lstat()
        if (
            stat.S_ISLNK(metadata.st_mode)
            or (os.name == "nt" and metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            or not stat.S_ISDIR(metadata.st_mode)
        ):
            raise AgentError("transfer.invalidPath", "Transfer directory is unavailable")
        temporary = directory / f".download-{uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as handle:
                if os.name == "posix":
                    os.fchmod(handle.fileno(), 0o600)
                await self.download_into(
                    transfer,
                    handle,
                    expected_sha256=expected_sha256,
                    progress=progress,
                )
                handle.flush()
                os.fsync(handle.fileno())
            return temporary
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    async def download_into(
        self,
        transfer: TransferSpec,
        handle: BinaryIO,
        *,
        expected_sha256: str,
        progress: CopyProgress,
    ) -> None:
        url = self._validated_url(transfer.url)
        digest = hashlib.sha256()
        try:
            async with self.client.stream(
                "GET",
                url,
                headers=self._headers(transfer.token),
            ) as response:
                if response.status_code != 200:
                    raise AgentError("transfer.failed", "Backend download failed")
                async for chunk in response.aiter_bytes(CHUNK_SIZE):
                    if progress.copied + len(chunk) > progress.total:
                        raise AgentError(
                            "transfer.invalidContent", "Downloaded content is too large"
                        )
                    digest.update(chunk)
                    if await progress.work(handle.write, chunk) != len(chunk):
                        raise AgentError("transfer.failed", "Incomplete file write")
                    progress.advance(len(chunk))
            if progress.copied != progress.total or digest.hexdigest() != expected_sha256:
                raise AgentError("transfer.invalidContent", "Downloaded content failed validation")
        except httpx.HTTPError as exc:
            raise AgentError("transfer.failed", "Backend download failed") from exc

    async def upload(
        self,
        transfer: TransferSpec,
        source,
        *,
        size: int,
        sha256: str,
        progress: CopyProgress | None = None,
    ) -> None:
        url = self._validated_url(transfer.url)
        if progress is None:
            progress = CopyProgress(self.max_bytes)
        progress.start(size)

        digest = hashlib.sha256()

        async def chunks():
            while chunk := await progress.work(source.read, CHUNK_SIZE):
                progress.check()
                if progress.copied + len(chunk) > size:
                    raise AgentError("transfer.invalidContent", "Upload content is too large")
                digest.update(chunk)
                yield chunk
                progress.advance(len(chunk))
            progress.check()
            if progress.copied != size or digest.hexdigest() != sha256:
                raise AgentError("transfer.invalidContent", "Upload content failed validation")

        try:
            response = await self.client.put(
                url,
                headers={
                    **self._headers(transfer.token),
                    "Content-Length": str(size),
                    "Digest": f"sha-256={base64.b64encode(bytes.fromhex(sha256)).decode()}",
                },
                content=chunks(),
            )
            if response.status_code < 200 or response.status_code >= 300:
                raise AgentError("transfer.failed", "Backend upload failed")
        except httpx.HTTPError as exc:
            raise AgentError("transfer.failed", "Backend upload failed") from exc

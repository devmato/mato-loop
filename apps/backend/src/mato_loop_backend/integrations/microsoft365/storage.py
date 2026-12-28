from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import quote
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.files.adapters import entry, page
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.integrations.microsoft365.client import (
    DIRECT_DRIVE_UPLOAD_BYTES,
    MAX_DRIVE_FILE_BYTES,
    DriveItem,
    GraphClient,
    Microsoft365Config,
    Microsoft365Error,
)
from mato_loop_backend.integrations.microsoft365.oauth import access_token
from mato_loop_backend.integrations.microsoft365.onedrive import drive_path, require_drive_access
from mato_loop_backend.settings import (
    IntegrationInstance,
    IntegrationSettings,
    load_effective_integrations,
)

if TYPE_CHECKING:
    from mato_loop_backend.permissions.policy import PermissionRequest
    from mato_loop_backend.tools.context import ToolContext


@contextmanager
def _graph_errors() -> Iterator[None]:
    try:
        yield
    except RootFileError:
        raise
    except Microsoft365Error as exc:
        if exc.code in {
            "integration.permissionDenied", "microsoft365.featureDisabled",
            "microsoft365.authorizationRequired",
        }:
            raise RootFileError("file.accessDenied", "OneDrive access denied") from None
        code, message = {
            "integration.remoteNotFound": ("file.pathNotFound", "OneDrive path not found"),
            "integration.attachmentTooLarge": ("file.tooLarge", "OneDrive file is too large"),
            "integration.staleReference": ("file.changed", "OneDrive item changed"),
            "file.pathAlreadyExists": ("file.pathAlreadyExists", "Destination already exists"),
            "integration.outcomeUnknown": ("integration.outcomeUnknown", "Check OneDrive before retrying"),
        }.get(exc.code, ("file.unavailable", "OneDrive is unavailable"))
        raise RootFileError(code, message) from None
    except (ValueError, httpx.InvalidURL, httpx.HTTPError, TimeoutError):
        raise RootFileError("file.unavailable", "Invalid OneDrive response or configuration") from None


def _parts(path: str) -> tuple[str, ...]:
    parts = RootFileService._parts(path)
    if any(
        len(part) > 255 or part != part.strip() or part.endswith(".")
        or any(char in part for char in ':*?"<>|')
        for part in parts
    ):
        raise RootFileError("file.invalidPath", "Invalid OneDrive path")
    return parts


def _item_url(item: DriveItem) -> str:
    return "/me/drive/items/" + quote(item.id, safe="")


def _tag(value: str | None) -> str:
    if not value or value.strip() in {"", "*"} or not value.isascii() or not value.isprintable():
        raise RootFileError("file.changed", "Missing or invalid OneDrive version")
    return value


def _check(item: DriveItem, path: str, drive_id: str) -> None:
    if (
        item.remoteItem is not None or item.deleted is not None or item.package is not None
        or (item.folder is None) == (item.file is None)
    ):
        raise RootFileError("file.unsupportedType", "Unsupported OneDrive item")
    if (
        item.id in {".", ".."} or "/" in item.id or "\\" in item.id
        or not item.parentReference or item.parentReference.driveId != drive_id
        or drive_path(item) != path
    ):
        raise RootFileError("file.accessDenied", "OneDrive item is outside the requested path")


@dataclass(frozen=True)
class _Drive:
    graph: GraphClient
    drive_id: str
    base: DriveItem
    folder: str

    async def lookup(self, path: str) -> DriveItem:
        if path == self.folder:
            return self.base
        item = await self.graph.drive_item_by_path(path)
        _check(item, path, self.drive_id)
        return item

    async def directory(self, path: str) -> DriveItem:
        item = await self.lookup(path)
        if item.folder is None:
            raise RootFileError("file.directoryNotFound", "Expected a OneDrive folder")
        return item

    async def destination(self, path: str) -> tuple[DriveItem, str]:
        # Also reject an existing spelling that only differs in case. The Graph
        # mutation must still fail on conflict if another writer races this check.
        try:
            await self.graph.drive_item_by_path(path)
        except Microsoft365Error as exc:
            if exc.code != "integration.remoteNotFound":
                raise
        else:
            raise RootFileError("file.pathAlreadyExists", "Destination already exists")
        parent, _, name = path.rpartition("/")
        return await self.directory(parent or "/"), name

    async def download(self, path: str, item: DriveItem, limit: int) -> bytes:
        if item.file is None:
            raise RootFileError("file.notAFile", "Expected a OneDrive file")
        if item.size > limit:
            raise RootFileError("file.tooLarge", "OneDrive file exceeds the read limit")
        data = await self.graph.download_drive_item(item.id, max_bytes=limit)
        current = await self.graph.drive_item_by_id(item.id)
        _check(current, path, self.drive_id)
        if current.id != item.id or current.file is None or current.eTag != item.eTag:
            raise RootFileError("file.changed", "OneDrive item changed during download")
        return data


class DriveStorage:
    """One operation's owner-scoped OneDrive mount, never a cached Graph session."""

    def __init__(self, db: AsyncSession, user_id: UUID, integration_id: UUID, folder: str,
                 *, expected_binding: str | None = None):
        self.expected_binding = expected_binding
        self.db = db
        self.user_id = user_id
        self.integration_id = integration_id
        if folder in {"/", "."}:
            self.folder = "/"
        else:
            parts = _parts(folder.removeprefix("/").removesuffix("/"))
            if not parts:
                raise RootFileError("file.invalidRoot", "Invalid OneDrive folder")
            self.folder = "/" + "/".join(parts)
        self._revision: str | None = None

    def _path(self, path: str, *, write: bool = False) -> str:
        parts = _parts(path)
        if not parts:
            if write:
                raise RootFileError("file.rootMutationForbidden", "Cannot change the mounted folder")
            return self.folder
        return self.folder.rstrip("/") + "/" + path

    def _connection(self, settings: IntegrationSettings, write: bool) -> IntegrationInstance:
        instance = next((item for item in settings.instances if item.id == self.integration_id), None)
        if (
            not instance or not instance.enabled or instance.owner_id != self.user_id
            or instance.integration_type != "microsoft365" or instance.adapter_type != "microsoft_graph"
            or instance.credential_id is None
        ):
            raise RootFileError("file.accessDenied", "OneDrive connection unavailable")
        config = Microsoft365Config.model_validate(instance.config)
        # Every operation below uses only exact paths constructed beneath this folder.
        require_drive_access(config, self.folder, write=write)
        if self._revision is not None and self._revision != self._binding(instance):
            raise RootFileError("file.changed", "OneDrive connection changed")
        return instance

    @staticmethod
    def _binding(instance: IntegrationInstance) -> str:
        from mato_loop_backend.integrations.microsoft365.adapter import binding_revision

        return hashlib.sha256(binding_revision(instance).encode()).hexdigest()

    async def authorize(self, context: ToolContext, path: str, write: bool) -> PermissionRequest | None:
        from mato_loop_backend.integrations.microsoft365.adapter import (
            ONEDRIVE_READ,
            ONEDRIVE_WRITE,
        )
        from mato_loop_backend.permissions.policy import (
            PermissionDecision,
            PermissionDisplayItem,
            integration_operation_permission,
        )

        if context.session.user_id != self.user_id:
            return None
        target = self._path(path, write=write)
        action = ONEDRIVE_WRITE if write else ONEDRIVE_READ
        with _graph_errors():
            instance = self._connection(await context.current_integrations(), write)
            revision = self._binding(instance)
            # Session grants compare binding revisions, not operation keys.
            binding = json.dumps({
                "connection": revision, "owner": str(self.user_id), "folder": self.folder,
                "mount": self.expected_binding, "path": path, "action": action.capability,
            }, sort_keys=True, separators=(",", ":"))
            request = integration_operation_permission(
                capability=action.capability, integration_id=instance.id,
                binding_revision=binding, operation_key=f"vfs:{action.capability}",
                title="OneDrive-Dateien ändern?" if write else "OneDrive-Dateien lesen?",
                summary="Der Agent möchte auf OneDrive zugreifen.",
                resource_display=instance.name, action_kind="m365_drive_write" if write else "m365_drive_read",
                display_items=(PermissionDisplayItem("Ordner", self.folder), PermissionDisplayItem("Ziel", target)),
            )
        if await context.ask(request) != PermissionDecision.ALLOW:
            return None
        with _graph_errors():
            self._revision = revision
            self._connection(await context.current_integrations(), write)
        return request

    async def _open(self, *, write: bool = False) -> _Drive:
        settings = await load_effective_integrations(self.db, self.user_id)
        instance = self._connection(settings, write)
        graph = GraphClient(await access_token(instance))
        root = await graph.drive_item("/me/drive/root")
        drive_id = root.parentReference.driveId if root.parentReference else None
        if not drive_id or drive_id in {".", ".."}:
            raise RootFileError("file.invalidRoot", "Missing OneDrive identity")
        _check(root, "/", drive_id)
        drive = _Drive(graph, drive_id, root, "/")
        base = root if self.folder == "/" else await drive.directory(self.folder)
        binding = hashlib.sha256(json.dumps([drive_id, base.id]).encode()).hexdigest()
        if self.expected_binding and self.expected_binding != binding:
            raise RootFileError("file.changed", "OneDrive account or mounted folder changed")
        self.expected_binding = binding
        return _Drive(graph, drive_id, base, self.folder)

    async def mount_binding(self) -> str:
        with _graph_errors():
            await self._open()
            assert self.expected_binding is not None
            return self.expected_binding

    @staticmethod
    def _entry(path: str, item: DriveItem) -> dict:
        modified = item.lastModifiedDateTime
        return entry(path, 'directory' if item.folder is not None else 'file',
                     item.size if item.file is not None and 'size' in item.model_fields_set else None,
                     datetime.fromisoformat(modified).timestamp() if modified else None)

    async def stat(self, path: str) -> dict:
        target = self._path(path)
        with _graph_errors():
            drive = await self._open()
            return self._entry(path, await drive.lookup(target))

    async def list(self, path: str, offset: int = 0, limit: int = 1000) -> dict:
        target = self._path(path)
        with _graph_errors():
            drive = await self._open()
            folder = await drive.directory(target)
            result = []
            cursor = None
            for _ in range(100):
                items, cursor = await drive.graph.drive_children(folder=folder, limit=100, cursor=cursor)
                for item in items:
                    if item.remoteItem is not None or item.package is not None or item.deleted is not None:
                        continue
                    if len(_parts(item.name)) != 1:
                        raise RootFileError("file.invalidName", "Invalid OneDrive child name")
                    child = item.name if path == "." else path + "/" + item.name
                    _check(item, self._path(child), drive.drive_id)
                    result.append(self._entry(child, item))
                if not cursor or len(result) > offset + limit:
                    return page(result, offset, limit)
            raise RootFileError("file.operationTooLarge", "Too many OneDrive pages")

    async def read(self, path: str, limit: int) -> bytes:
        target = self._path(path)
        with _graph_errors():
            drive = await self._open()
            return await drive.download(target, await drive.lookup(target), min(limit, MAX_DRIVE_FILE_BYTES))

    async def write(self, path: str, data: bytes, expected: str | None = None) -> None:
        target = self._path(path, write=True)
        # A chunked replacement only checks If-Match at session creation, not commit.
        if len(data) > (MAX_DRIVE_FILE_BYTES if expected is None else DIRECT_DRIVE_UPLOAD_BYTES):
            raise RootFileError("file.tooLarge", "OneDrive upload exceeds the write limit")
        with _graph_errors():
            drive = await self._open(write=True)
            if expected is None:
                parent, name = await drive.destination(target)
                try:
                    result = await drive.graph.upload_drive_item(data, parent_id=parent.id, name=name)
                except Microsoft365Error as exc:
                    if exc.code == "integration.staleReference":
                        raise RootFileError("file.pathAlreadyExists", "Destination already exists") from None
                    raise
            else:
                item = await drive.lookup(target)
                etag = _tag(item.eTag)
                current = await drive.download(target, item, MAX_DRIVE_FILE_BYTES)
                if hashlib.sha256(current).hexdigest() != expected:
                    raise RootFileError("file.changed", "OneDrive file changed since it was read")
                result = await drive.graph.upload_drive_item(data, item_id=item.id, etag=etag)
            if result.file is None or expected is not None and result.id != item.id:
                raise RootFileError("integration.outcomeUnknown", "Check OneDrive before retrying")
            _check(result, target, drive.drive_id)

    async def mkdir(self, path: str) -> None:
        target = self._path(path, write=True)
        with _graph_errors():
            drive = await self._open(write=True)
            parent, name = await drive.destination(target)
            result = await drive.graph.mutate(
                "POST", _item_url(parent) + "/children",
                payload={"name": name, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"},
            )
            _check(DriveItem.model_validate(result), target, drive.drive_id)

    async def delete(self, path: str, recursive: bool) -> None:
        target = self._path(path, write=True)
        with _graph_errors():
            drive = await self._open(write=True)
            item = await drive.lookup(target)
            tag = item.eTag
            if item.folder is not None and not recursive:
                # Folder eTags alone do not fence additions to an empty folder.
                if item.folder.get("childCount") != 0:
                    raise RootFileError("file.directoryNotEmpty", "OneDrive folder is not empty")
                if not item.cTag:
                    raise RootFileError("integration.operationUnsupported", "Cannot guarantee empty folder deletion")
                tag = item.cTag
            await drive.graph.mutate("DELETE", _item_url(item), etag=_tag(tag))

    async def move(self, source: str, destination: str) -> None:
        start = self._path(source, write=True)
        target = self._path(destination, write=True)
        if target.casefold().startswith(start.casefold() + "/"):
            raise RootFileError("file.invalidDestination", "Destination is inside the source")
        with _graph_errors():
            drive = await self._open(write=True)
            parent, name = await drive.destination(target)
            item = await drive.lookup(start)
            result = await drive.graph.mutate(
                "PATCH", _item_url(item), etag=_tag(item.eTag),
                payload={"name": name, "parentReference": {"id": parent.id}, "@microsoft.graph.conflictBehavior": "fail"},
            )
            moved = DriveItem.model_validate(result)
            if (
                moved.id != item.id or moved.remoteItem is not None
                or not moved.parentReference or moved.parentReference.driveId != drive.drive_id
                or drive_path(moved) != target
            ):
                raise RootFileError("integration.outcomeUnknown", "Check OneDrive before retrying")

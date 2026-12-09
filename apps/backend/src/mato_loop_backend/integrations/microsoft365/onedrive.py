from __future__ import annotations

from typing import Any
from urllib.parse import quote, unquote

from pydantic import BaseModel, Field, ValidationError

from mato_loop_backend.integrations.microsoft365.client import (
    DriveItem,
    GraphClient,
    Microsoft365Config,
    Microsoft365Error,
)


class DriveReference(BaseModel):
    item_id: str = Field(min_length=1, max_length=4096)
    path: str = Field(min_length=1, max_length=8192)
    name: str = Field(min_length=1, max_length=1024)
    etag: str | None = Field(default=None, max_length=4096)
    is_folder: bool = False


def drive_path(item: DriveItem) -> str:
    if item.root is not None and item.folder is not None:
        return "/"
    parent = item.parentReference
    if parent is None:
        raise Microsoft365Error("integration.invalidResponse")
    prefix, separator, relative = parent.path.partition(":/")
    if not separator:
        prefix = prefix.removesuffix(":")
    allowed_prefixes = {"/drive/root"}
    if parent.driveId:
        # Graph returns the drive ID either raw (business drives: "b!...") or percent-encoded.
        allowed_prefixes.update(
            "/drives/" + drive_id + "/root"
            for drive_id in (parent.driveId, quote(parent.driveId, safe=""))
        )
    if prefix not in allowed_prefixes:
        raise Microsoft365Error("integration.invalidResponse")
    try:
        parts = [unquote(part, errors="strict") for part in relative.split("/")] if relative else []
    except UnicodeDecodeError as exc:
        raise Microsoft365Error("integration.invalidResponse") from exc
    parts.append(item.name)
    if any(part in {"", ".", ".."} or "/" in part or "\\" in part for part in parts):
        raise Microsoft365Error("integration.invalidResponse")
    return "/" + "/".join(parts)


def normalize_drive_path(value: str) -> str:
    plain = value.strip("/")
    if not plain:
        return "/"
    path = "/" + plain
    if any(part in {"", ".", ".."} for part in path.strip("/").split("/")):
        raise Microsoft365Error("tool.invalidArguments")
    return path


def require_drive_access(config: Microsoft365Config, path: str, *, write: bool = False) -> None:
    if not config.read_files or (write and not config.write_files):
        raise Microsoft365Error("microsoft365.featureDisabled")
    normalized = normalize_drive_path(path)
    if config.file_access == "all":
        return
    if not any(
        normalized == "/" + root
        or normalized.startswith("/" + root + "/")
        for root in config.file_folders
    ):
        raise Microsoft365Error("integration.permissionDenied")


def payload(item: DriveItem, config: Microsoft365Config) -> dict[str, Any]:
    if item.remoteItem is not None:
        raise Microsoft365Error("integration.operationUnsupported")
    path = drive_path(item)
    require_drive_access(config, path)
    return {
        "id": item.id,
        "name": item.name,
        "path": path,
        "size": item.size,
        "etag": item.eTag,
        "modifiedAt": item.lastModifiedDateTime,
        "webUrl": item.webUrl,
        "isFolder": item.folder is not None,
        "mimeType": item.file.mimeType if item.file is not None else None,
    }


async def folder_children(
    client: GraphClient, path: str, *, max_pages: int = 10
) -> tuple[list[dict[str, Any]], bool]:
    normalized = normalize_drive_path(path)
    folder = (
        await client.drive_item("/me/drive/root")
        if normalized == "/"
        else await client.drive_item_by_path(normalized)
    )
    if folder.folder is None or folder.remoteItem is not None:
        raise Microsoft365Error("tool.invalidArguments")
    result: list[dict[str, Any]] = []
    cursor = None
    for _ in range(max_pages):
        items, cursor = await client.drive_children(folder=folder, limit=200, cursor=cursor)
        result.extend(
            {
                "name": item.name,
                "path": drive_path(item),
                "hasChildren": bool(item.folder.get("childCount")),
            }
            for item in items
            if item.folder is not None and item.remoteItem is None
        )
        if not cursor:
            break
    return result, bool(cursor)


async def accessible_roots(
    client: GraphClient, config: Microsoft365Config
) -> list[DriveItem]:
    if not config.read_files:
        raise Microsoft365Error("microsoft365.featureDisabled")
    if config.file_access == "all":
        root = await client.drive_item("/me/drive/root")
        result = [root]
    else:
        result = [
            await client.drive_item_by_path(path)
            for path in config.file_folders
        ]
    for item in result:
        if item.remoteItem is not None or (
            config.file_access != "all" and item.folder is None
        ):
            raise Microsoft365Error("microsoft365.configurationInvalid")
        require_drive_access(config, drive_path(item))
    return result


async def inspect_item(
    client: GraphClient, config: Microsoft365Config, item_id: str, *, write: bool = False
) -> DriveItem:
    item = await client.drive_item_by_id(item_id)
    if item.remoteItem is not None:
        raise Microsoft365Error("integration.operationUnsupported")
    require_drive_access(config, drive_path(item), write=write)
    return item


def reference(item: DriveItem, config: Microsoft365Config) -> DriveReference:
    return DriveReference(
        item_id=item.id,
        path=drive_path(item),
        name=item.name,
        etag=item.eTag,
        is_folder=item.folder is not None,
    )


def same_target(value: DriveReference, item: DriveItem, config: Microsoft365Config) -> bool:
    current = reference(item, config)
    return (
        value.item_id == current.item_id
        and value.path == current.path
        and value.name == current.name
        and value.is_folder == current.is_folder
    )


def decode_reference(value: str) -> DriveReference:
    try:
        return DriveReference.model_validate_json(value)
    except (ValueError, ValidationError) as exc:
        raise Microsoft365Error("integration.staleReference") from exc


def child_path(folder: DriveReference, name: str) -> str:
    if not folder.is_folder:
        raise Microsoft365Error("tool.invalidArguments")
    return normalize_drive_path(folder.path + "/" + name)

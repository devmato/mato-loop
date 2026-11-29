"""Private Chromium profiles, tab checkpoints, and no-follow staging streams."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import chain
from pathlib import Path
from time import time
from typing import BinaryIO, Literal
from uuid import UUID

from .browser_contracts import BrowserNavigationArguments
from .errors import AgentError

TAB_RETENTION_SECONDS = 7 * 24 * 60 * 60


def prune_tabs(root: Path) -> None:
    cutoff = time() - TAB_RETENTION_SECONDS
    for path in chain(root.glob("tabs-*.json"), root.glob(".tabs-*")):
        try:
            if expired_checkpoint(path, cutoff):
                path.unlink(missing_ok=True)
        except OSError:
            continue


def tab_checkpoint(root: Path, session_id: str) -> Path:
    return root / f"tabs-{UUID(session_id)}.json"


def session_profile(root: Path, session_id: str) -> Path:
    # Deliberately distinct from the legacy shared browser/profile and live directories.
    return root / f"profile-v1-{UUID(session_id)}"


def expired_checkpoint(path: Path, cutoff: float) -> bool:
    if path.lstat().st_mtime > cutoff:
        return False
    if not path.name.startswith("tabs-") or path.suffix != ".json":
        return True  # Interrupted writes never count as durable tab data.
    try:
        profile = session_profile(path.parent, path.stem.removeprefix("tabs-"))
        metadata = profile.lstat()
    except (ValueError, FileNotFoundError):
        return True
    return not stat.S_ISDIR(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def checkpoint_exists(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(metadata.st_mode) or (
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise AgentError("browser.profileOwnerMismatch", "Invalid tab checkpoint type")
    return True


def delete_tabs(path: Path) -> None:
    # Failed atomic writes can leave a chat-specific temporary checkpoint after a crash.
    for checkpoint in chain((path,), path.parent.glob(f".{path.name}-*")):
        if checkpoint_exists(checkpoint):
            checkpoint.unlink(missing_ok=True)


def restorable_url(url: str) -> str:
    try:
        if len(url) <= 4096:
            return BrowserNavigationArguments.manual_url(url) or "about:blank"
    except ValueError:
        pass
    return "about:blank"


def read_tabs(path: Path) -> tuple[list[str], int]:
    try:
        if expired_checkpoint(path, time() - TAB_RETENTION_SECONDS):
            return [], 0
        with browser_file(path) as handle:
            payload = handle.read(1_048_577)
        if len(payload) > 1_048_576:
            return [], 0
        data = json.loads(payload)
        urls, active = data["urls"], data["active"]
        if isinstance(urls, list) and 0 < len(urls) <= 32 and type(active) is int:
            if all(isinstance(url, str) and restorable_url(url) == url for url in urls):
                if any(url != "about:blank" for url in urls) and 0 <= active < len(urls):
                    return urls, active
    except (OSError, AgentError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return [], 0


def write_tabs(path: Path, urls: list[str], active: int) -> None:
    if not any(url != "about:blank" for url in urls):
        path.unlink(missing_ok=True)
        return
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"urls": urls, "active": active}, handle, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def browser_file(
    path: Path, mode: Literal["rb", "wb", "r+b"] = "rb", *, create: bool = False
) -> Iterator[BinaryIO]:
    if sys.platform == "win32":
        from . import windows_handles

        with windows_handles.parent(path.as_posix(), write=create) as (parent, name):
            try:
                with windows_handles.child(
                    parent, name, create=create, write=mode != "rb"
                ) as handle:
                    with windows_handles.stream(handle, mode) as stream:
                        yield stream
            except AgentError as exc:
                if create and exc.code == "path.exists":
                    raise FileExistsError(path) from exc
                raise
    else:
        flags = os.O_RDONLY if mode == "rb" else os.O_RDWR if "+" in mode else os.O_WRONLY
        if create:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(path, flags | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, mode) as stream:
            yield stream

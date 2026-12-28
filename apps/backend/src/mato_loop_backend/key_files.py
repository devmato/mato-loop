import os
import stat
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from uuid import uuid4


def load_key_file(path: Path, generate: Callable[[], bytes] | None = None) -> bytes:
    """Never follow links. Without a generator the entire operation is read-only."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor or ".", flags)
    try:
        for part in path.parent.parts:
            if part == path.anchor:
                continue
            try:
                child = os.open(part, flags, dir_fd=directory)
            except FileNotFoundError:
                if generate is None:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=directory)
                child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child

        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(path.name, flags, dir_fd=directory)
        except FileNotFoundError:
            if generate is None:
                raise
            _publish(directory, path.name, generate())
            fd = os.open(path.name, flags, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                raise ValueError("Invalid key file")
            if generate is not None and stat.S_IMODE(info.st_mode) != 0o600:
                if info.st_nlink != 1 or info.st_uid != os.geteuid():
                    raise PermissionError("Unsafe key file permissions")
                os.fchmod(fd, 0o600)
            return stream.read(4096)
    finally:
        os.close(directory)


def _publish(directory: int, name: str, data: bytes) -> None:
    temporary = f".{uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        # Never overwrite another creator's key. All callers read the published file.
        with suppress(FileExistsError):
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=directory)
    os.fsync(directory)

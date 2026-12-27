"""Private, lock-keyed Python environment for the native package's browser worker."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from .errors import AgentError

PAYLOAD = Path(__file__).with_name("worker.pyz")
PYTHON = "3.13.12"
Run = Callable[[list[str], dict[str, str]], Awaitable[int]]


def check_path(path: Path, *, directory: bool = True) -> None:
    info = path.lstat()
    if (
        not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or (os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022))
    ):
        raise AgentError("browser.setupFailed", "Unsafe private browser path")


class BrowserEnvironment:
    def __init__(self, data: Path):
        self.root = data.parent / "tools" / "browser-env"
        with zipfile.ZipFile(PAYLOAD) as bundle:
            self.requirements = bundle.read("requirements.txt")
            self.wheel = json.loads(bundle.read("uv.json"))
        # Worker source is release-specific, but unchanged dependencies work across revisions.
        digest = hashlib.sha256(PYTHON.encode() + self.wheel["hash"].encode() + self.requirements)
        self.venv = self.root / digest.hexdigest()[:24]
        # Windows uninstall only accepts uv's minor-version junction under tools/python.
        self.managed = (self.root.parent if os.name == "nt" else self.root) / "python"

    def directories(self, *, create: bool = False) -> None:
        base = self.root.parent.parent
        if (
            not base.is_absolute()
            or base.resolve(strict=True) != base
            or (os.name == "posix" and not os.getuid())
        ):
            raise AgentError("browser.setupFailed", "Invalid native browser installation root")
        check_path(base)
        for path in (self.root.parent, self.root, self.managed):
            if create:
                path.mkdir(mode=0o700, exist_ok=True)
            check_path(path)

    def interpreter(self, venv: Path) -> Path:
        check_path(venv)
        config = venv / "pyvenv.cfg"
        check_path(config, directory=False)
        lines = config.read_text(encoding="utf-8").splitlines()
        settings = dict(line.split(" = ", 1) for line in lines if " = " in line)
        home = Path(settings.get("home", ""))
        if (
            settings.get("include-system-site-packages") != "false"
            or not home.is_absolute()
            or not home.resolve(strict=True).is_relative_to(self.managed)
        ):
            raise AgentError("browser.setupFailed", "Browser Python must be privately managed")
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        check_path(python.parent)
        # On POSIX uv links the launcher to its managed CPython; Windows uses a redirector.
        if os.name == "nt":
            check_path(python, directory=False)
            target = home / "python.exe"
        else:
            target = python.resolve(strict=True)
        if not target.is_relative_to(self.managed):
            raise AgentError("browser.setupFailed", "Browser interpreter escaped installation")
        check_path(target, directory=False)
        return python

    def command(self) -> list[str]:
        self.directories()
        python = self.interpreter(self.venv)
        site = self.venv / ("Lib" if os.name == "nt" else "lib/python3.13") / "site-packages"
        if site.resolve(strict=True) != site:
            raise AgentError("browser.setupFailed", "Invalid browser package directory")
        check_path(site)
        for package in ("playwright", "PIL", "pydantic"):
            check_path(site / package)
            check_path(site / package / "__init__.py", directory=False)
        driver = site / "playwright" / "driver"
        check_path(driver)
        check_path(driver / ("node.exe" if os.name == "nt" else "node"), directory=False)
        return [str(python), "-I", "-X", "utf8", "-u"]

    def worker_command(self) -> list[str] | None:
        try:
            return [*self.command(), str(PAYLOAD)]
        except (OSError, ValueError, AgentError):
            return None

    async def bootstrap(self, work: Path) -> Path:
        # Only the platform-specific uv wheel recorded in the release's uv.lock is executable.
        archive = work / "uv.whl"
        digest = hashlib.sha256()
        async with (
            httpx.AsyncClient(timeout=90) as client,
            client.stream("GET", self.wheel["url"]) as response,
        ):
            response.raise_for_status()
            with archive.open("xb") as output:
                async for chunk in response.aiter_bytes():
                    if output.tell() + len(chunk) > self.wheel["size"]:
                        raise AgentError("browser.setupFailed", "Unexpected uv download size")
                    digest.update(chunk)
                    output.write(chunk)
        if f"sha256:{digest.hexdigest()}" != self.wheel["hash"]:
            raise AgentError("browser.setupFailed", "Invalid uv download checksum")
        uv = work / ("uv.exe" if os.name == "nt" else "uv")
        with zipfile.ZipFile(archive) as wheel:
            (member,) = [name for name in wheel.namelist() if name.endswith("/scripts/" + uv.name)]
            with wheel.open(member) as source, uv.open("xb") as dest:
                shutil.copyfileobj(source, dest)
        uv.chmod(0o700)
        return uv

    async def prepare(self, run: Run, environment: dict[str, str]) -> None:
        self.directories(create=True)
        if self.worker_command():
            return
        print("Preparing private browser Python and locked packages.", flush=True)
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            work = Path(temporary)
            uv = [str(await self.bootstrap(work)), "--no-config", "--no-cache"]
            env = dict(environment, UV_PYTHON_INSTALL_DIR=str(self.managed), UV_NO_PROGRESS="1")
            requirements = work / "requirements.txt"
            requirements.write_bytes(self.requirements)
            staged = work / "env"
            create = [*uv, "venv", "--managed-python", "--python", PYTHON, "--relocatable"]
            if await run([*create, str(staged)], env):
                raise AgentError("browser.setupFailed", "Private browser Python setup failed")
            install = [*uv, "pip", "sync", "--python", str(self.interpreter(staged))]
            locked = ["--require-hashes", "--only-binary", ":all:", str(requirements)]
            if await run([*install, *locked], env):
                raise AgentError("browser.setupFailed", "Browser package installation failed")
            # Never mutate a previous dependency set or expose a half-installed worker.
            if self.worker_command():
                return
            if self.venv.exists():
                check_path(self.venv)
                self.venv.rename(work / "incomplete")
            staged.rename(self.venv)

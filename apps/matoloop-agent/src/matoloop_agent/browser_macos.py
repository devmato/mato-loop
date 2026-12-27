"""User-only macOS lifecycle for the shared Playwright browser worker."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import signal
import sys
import tomllib
from pathlib import Path

from .browser import BrowserManager, NativeBrowserRuntime
from .browser import finish_setup as run_setup
from .browser_storage import browser_file
from .errors import AgentError


class MacOSBrowserRuntime(NativeBrowserRuntime):
    def __init__(self, config, terminal, filesystem=None):
        config = config.model_copy()
        config._data_directory = config.data_dir.resolve()
        super().__init__(config, terminal, filesystem)
        self.container = False
        self.installation = config.data_dir.parent / "tools" / "browser"

    @property
    def supported(self) -> bool:
        return sys.platform == "darwin" and platform.machine() == "arm64" and os.getuid() != 0

    def environment(self) -> tuple[dict[str, str], dict]:
        if not self.supported:
            raise AgentError("browser.unsupported", "Browser requires a native Apple Silicon user")
        import pwd

        user = pwd.getpwuid(os.getuid())
        return {
            "HOME": str(self.config.data_dir / "tools" / "browser"),
            "USER": user.pw_name,
            "LOGNAME": user.pw_name,
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "LANG": "en_US.UTF-8",
            "PLAYWRIGHT_BROWSERS_PATH": str(self.installation),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
        }, {}

    def setup_environment(self) -> dict[str, str]:
        environment = super().setup_environment()
        environment.update(
            UV_CACHE_DIR=str(self.config.data_dir.parent / "cache" / "uv"),
            UV_PYTHON_INSTALL_DIR=str(self.config.data_dir.parent / "tools" / "python"),
            UV_NO_PROGRESS="1",
        )
        return environment

    def storage_directory(self, path: Path, *, create: bool = True) -> None:
        self.directory(path, 0o700, os.getuid(), create=create)

    def source_install_command(self) -> list[str]:
        # Never mutate a system interpreter or use tools from Homebrew/PATH.
        if sys.prefix == sys.base_prefix:
            raise AgentError("browser.setupFailed", "Browser setup requires a private runtime")
        self.storage_directory(Path(sys.prefix).resolve())
        data = self.config.data_dir
        uv = data.parent / "tools/bin/uv"
        self.storage_directory(uv.parent)
        if not uv.is_file() or uv.is_symlink() or uv.stat().st_uid != os.getuid():
            raise AgentError("browser.setupFailed", "Browser setup requires private uv")
        return [str(uv), "pip", "install", "--python", sys.executable, *browser_packages(data)]

    async def run_installer(self, command: list[str], env: dict[str, str]) -> int:
        return await setup_command(command, env)


class MacOSBrowserManager(BrowserManager, MacOSBrowserRuntime):
    runtime_class = MacOSBrowserRuntime


def browser_packages(data: Path) -> list[str]:
    """Reuse the browser group from managed source or an explicit development checkout."""
    project = data.parent / "source" / "apps" / "matoloop-agent" / "pyproject.toml"
    state = data.parent / "install.json"
    if state.is_file():
        with browser_file(state) as handle:
            installation = json.load(handle)
        if installation.get("sourceType") == "checkout":
            project = Path(installation["source"]) / "apps/matoloop-agent/pyproject.toml"
    if not project.is_file():
        project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with browser_file(project) as handle:
        return tomllib.load(handle)["dependency-groups"]["browser"]


async def setup_command(command: list[str], environment: dict[str, str]) -> int:
    """Reap this command's group, including uv build and Playwright download children."""
    spawning = asyncio.create_task(
        asyncio.create_subprocess_exec(*command, env=environment, cwd="/", start_new_session=True)
    )
    try:
        process = await asyncio.shield(spawning)
        return await process.wait()
    finally:
        # Cancellation can arrive before create_subprocess_exec returns its process handle.
        while not spawning.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(spawning)
        process = spawning.result()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        reaping = asyncio.create_task(process.wait())
        while not reaping.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(reaping)
        reaping.result()


async def finish_setup(*, install_packages: bool = False) -> int:
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        os.umask(0o077)
        return await run_setup(MacOSBrowserManager, install_packages=install_packages)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)

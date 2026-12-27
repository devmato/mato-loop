"""Windows host lifecycle for the shared Playwright browser worker."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .browser import BrowserManager, NativeBrowserRuntime
from .browser import finish_setup as run_setup
from .errors import AgentError
from .windows_job import contain_process_tree as contain_process_tree


class WindowsBrowserRuntime(NativeBrowserRuntime):
    @property
    def supported(self) -> bool:
        return sys.platform == "win32"

    def environment(self) -> tuple[dict[str, str], dict]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key.upper()
            in {
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "TEMP",
                "TMP",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
            }
        }
        system = Path(os.environ["SystemRoot"])
        environment.update(
            PATH=os.pathsep.join(
                map(str, (Path(sys.executable).parent, system / "System32", system))
            ),
            PLAYWRIGHT_BROWSERS_PATH=str(self.installation),
            PYTHONIOENCODING="utf-8",
            PYTHONUNBUFFERED="1",
        )
        return environment, {}

    def worker_options(self) -> dict:
        return {
            "cwd": str(Path(sys.executable).parent),
            "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP,
        }

    def storage_directory(self, path: Path, *, create: bool = True) -> None:
        from . import windows_handles

        try:
            with windows_handles.directory(path.as_posix(), create=create):
                pass
        except AgentError as exc:
            if exc.code == "path.notFound":
                raise FileNotFoundError from None
            raise

    async def stop_worker(self, process) -> None:
        if process.returncode is not None:
            return
        # Windows terminate() skips Python cleanup. EOF lets Playwright close first.
        if process.stdin is not None:
            process.stdin.close()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 12)
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await asyncio.wait_for(process.wait(), 5)

    def setup_environment(self) -> dict[str, str]:
        env = super().setup_environment()
        if not self.private:
            uv = self.config.data_dir.parent / "tools/bin/uv.exe"
            executable = str(uv) if uv.is_file() else shutil.which("uv")
            if executable:
                env["MATOLOOP_BROWSER_UV_EXECUTABLE"] = executable
        return env

    def source_install_command(self) -> list[str]:
        uv = os.environ["MATOLOOP_BROWSER_UV_EXECUTABLE"]
        return [
            uv,
            "pip",
            "install",
            "--python",
            sys.executable,
            "pillow>=12.1.1,<13",
            "playwright==1.59.0",
        ]

    async def run_installer(self, command: list[str], env: dict[str, str]) -> int:
        process = await asyncio.create_subprocess_exec(*command, env=env, **self.worker_options())
        return await process.wait()


class WindowsBrowserManager(BrowserManager, WindowsBrowserRuntime):
    runtime_class = WindowsBrowserRuntime


async def finish_setup(*, install_packages: bool = False) -> int:
    return await run_setup(WindowsBrowserManager, install_packages=install_packages)

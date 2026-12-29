from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import shutil
import signal
import stat
import sys
import traceback
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4
from weakref import WeakValueDictionary

import websockets

from .browser_contracts import (
    BROWSER_FILE_RESULT,
    MAX_FILE_BYTES,
    BrowserActionResult,
    BrowserClipboardResult,
    BrowserExecuteArguments,
    BrowserFileOkResult,
    BrowserFilesResult,
    BrowserIdArguments,
    BrowserNavigationResult,
    BrowserOpenViewArguments,
    BrowserProfileArguments,
    BrowserResizeResult,
    BrowserSetupReadResult,
    BrowserStatus,
)
from .browser_environment import BrowserEnvironment
from .browser_storage import (
    browser_file,
    checkpoint_exists,
    delete_tabs,
    prune_tabs,
    read_tabs,
    session_profile,
    tab_checkpoint,
)
from .errors import AgentError
from .platform import FilesystemAdapter
from .temporary import integrated_environment
from .terminal import MAX_BUFFER_BYTES, TerminalManager

logger = logging.getLogger(__name__)
CONTAINER_INSTALLATION = Path("/usr/local/lib/matoloop-agent/tools/browser")
BROWSER_PATH = "/usr/local/bin:/usr/local/sbin:/usr/bin:/usr/sbin:/bin:/sbin"


def browser_command(command: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, command]
    return [sys.executable, "-m", "matoloop_agent", command]


def desktop_offer(config, session_id: str) -> dict | None:
    # Only the native account may opt its own instance, computer and chat in.
    if sys.platform != "win32" and os.getuid() == 0:
        return None
    url = urlsplit(config.backend_url or "")
    if url.scheme != "wss" or not config.agent_id:
        return None
    origin = f"https://{url.netloc.lower().removesuffix(':443')}"
    binding = hashlib.sha256(f"{origin}\n{config.agent_id}\n{session_id}".encode()).hexdigest()
    path = Path.home() / f".matoloop-view-{binding}"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 512:
            return None
        if sys.platform != "win32" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            return None
        with browser_file(path) as stream:
            data = json.loads(stream.read(513))
        if not isinstance(data, dict) or set(data) != {"port", "token", "proof"}:
            return None
        if type(data["port"]) is not int or not 1024 <= data["port"] <= 65535:
            return None
        for field in ("token", "proof"):
            value = data[field]
            if not isinstance(value, str) or len(value) != 64:
                return None
            if bytes.fromhex(value).hex() != value:
                return None
        return data
    except (OSError, AgentError, ValueError):
        return None


class BrowserRuntime:
    def __init__(
        self, config, terminal: TerminalManager | None, filesystem: FilesystemAdapter | None = None
    ) -> None:
        self.config = config
        self.terminal = terminal
        self.filesystem = filesystem
        self.lock = asyncio.Lock()
        self.worker = None
        self.private = (
            BrowserEnvironment(config.data_dir) if getattr(sys, "frozen", False) else None
        )
        self.container = not self.private and os.environ.get("MATOLOOP_AGENT_CONTAINER") == "1"
        self.installation = (
            CONTAINER_INSTALLATION
            if self.container
            else config.data_dir.parent / "tools" / "browser"
        )
        self.browser_id = None
        self.session_id = None
        self.pending_dispatches = 0
        self.view_tasks: set[asyncio.Task] = set()
        self.view_endpoint: dict | None = None
        self.setup = None
        self.setup_offset = 0
        self.setup_task: asyncio.Task[None] | None = None
        self.hold_setup_awake: Callable[[], AbstractContextManager[None]] = contextlib.nullcontext
        self.last_status = BrowserStatus(state="missing")

    @property
    def is_busy(self) -> bool:
        return (
            self.browser_id is not None
            or (self.setup is not None and self.setup.exit_code is None)
            or (self.setup_task is not None and not self.setup_task.done())
        )

    def environment(self) -> tuple[dict[str, str], dict]:
        import pwd

        user = pwd.getpwnam("matoloop-browser") if os.getuid() == 0 else pwd.getpwuid(os.getuid())
        environment = {
            "HOME": str(self.config.data_dir / "tools" / "browser"),
            "USER": user.pw_name,
            "LOGNAME": user.pw_name,
            "PATH": BROWSER_PATH,
            "LANG": "C.UTF-8",
            "PLAYWRIGHT_BROWSERS_PATH": str(self.installation),
            "MATOLOOP_AGENT_CONTAINER": "1" if self.container else "0",
            **integrated_environment(),
        }
        options = (
            {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []}
            if os.getuid() == 0
            else {}
        )
        return environment, options

    @staticmethod
    def directory(path: Path, mode: int, uid: int, *, create: bool = True) -> None:
        # Refuse symlinked ancestors, including a replaced persistent storage mount.
        for ancestor in reversed([path, *path.parents]):
            if ancestor == path and create:
                ancestor.mkdir(mode=mode, exist_ok=True)
            metadata = ancestor.lstat()
            if not stat.S_ISDIR(metadata.st_mode):
                raise AgentError(
                    "browser.profileOwnerMismatch", "Browser storage is not a directory"
                )
        metadata = path.lstat()
        if metadata.st_uid != uid:
            raise AgentError("browser.profileOwnerMismatch", "Browser storage owner differs")
        if create:
            path.chmod(mode)

    def storage_directory(self, path: Path, *, create: bool = True) -> None:
        self.directory(path, 0o711 if os.getuid() == 0 else 0o700, os.getuid(), create=create)

    def storage(self, owner_id: str | None = None, *, create: bool = True) -> Path:
        identity = hashlib.sha256(
            f"{self.config.backend_url}\n{self.config.agent_id}".encode()
        ).hexdigest()
        tools = self.config.data_dir / "tools"
        self.storage_directory(tools, create=create)
        base = tools / "browser"
        self.storage_directory(base, create=create)
        root = base / identity
        self.storage_directory(root, create=create)
        if owner_id is not None:
            self.check_storage_binding(root, owner_id, create=create)
        return root

    def check_storage_binding(self, root: Path, owner_id: str, *, create: bool) -> None:
        binding = json.dumps(
            {
                "owner": owner_id.lower(),
                "agent": self.config.agent_id,
                "backend": self.config.backend_url,
            },
            sort_keys=True,
        ).encode()
        marker = root / "binding"
        if create:
            try:
                with browser_file(marker, "wb", create=True) as handle:
                    handle.write(binding)
                return
            except FileExistsError:
                pass
        # Use one missing-path convention, including Windows browser_file().
        marker.lstat()
        with browser_file(marker) as handle:
            if handle.read(16_384) != binding:
                raise AgentError("browser.profileOwnerMismatch", "Browser binding differs")

    def runtime_root(self, root: Path, *, create: bool = True) -> Path:
        runtime = root / "browser"
        self.runtime_directory(runtime, create=create)
        return runtime

    def runtime_directory(self, path: Path, *, create: bool = True) -> None:
        _, options = self.environment()
        uid = options.get("user", os.getuid())
        if create:
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                pass
            else:
                if os.getuid() == 0:
                    os.chown(path, uid, options["group"], follow_symlinks=False)
        self.directory(path, 0o700, uid, create=create)

    def missing_python_packages(self) -> list[str]:
        if self.private:
            return [] if self.private.worker_command() else ["pillow", "playwright"]
        if self.container:
            return []
        from importlib.util import find_spec

        return [
            "pillow" if name == "PIL" else name
            for name in ("PIL", "playwright")
            if find_spec(name) is None
        ]

    async def run_installer(self, command: list[str], env: dict[str, str]) -> int:
        _, options = self.environment()
        process = await asyncio.create_subprocess_exec(*command, env=env, cwd="/", **options)
        return await process.wait()

    async def install_chromium(self, environment: dict[str, str]) -> None:
        if self.private:
            if self.installation != self.config.data_dir.parent / "tools" / "browser":
                raise AgentError("browser.setupFailed", "Invalid browser installation")
            await self.private.prepare(self.run_installer, environment)
        self.storage_directory(self.installation.parent)
        self.runtime_directory(self.installation)
        environment["PLAYWRIGHT_SKIP_BROWSER_GC"] = "1"
        python = self.private.command() if self.private else [sys.executable]
        print("Installing the matching Chromium version.", flush=True)
        command = [*python, "-m", "playwright", "install", "--no-shell", "chromium"]
        if await self.run_installer(command, environment):
            raise AgentError("browser.setupFailed", "Managed browser installation failed")

    @property
    def supported(self) -> bool:
        return sys.platform.startswith("linux")

    def worker_options(self) -> dict:
        return {"cwd": "/", "start_new_session": True}

    async def spawn(self, root: Path, *, setup_probe: bool = False) -> None:
        command = (
            self.private.worker_command() if self.private else browser_command("browser-worker")
        )
        if not command or (not self.private and self.missing_python_packages()):
            raise AgentError("browser.dependenciesMissing", "Required browser packages are missing")
        environment, options = self.environment()
        self.worker = await asyncio.create_subprocess_exec(
            *command,
            str(root),
            env=environment,
            **self.worker_options(),
            **options,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None if setup_probe else asyncio.subprocess.DEVNULL,
            limit=1024 * 1024,
        )

    async def rpc(self, op: str, **values) -> dict:
        if self.worker is None or self.worker.returncode is not None:
            raise AgentError("browser.notConnected", "Browser worker is unavailable")
        try:
            arguments = values.get("args")
            code_execution = (
                op == "execute"
                and isinstance(arguments, dict)
                and arguments.get("action")
                in {
                    "run_code",
                    "evaluate",
                }
            )
            uploading = isinstance(arguments, dict) and (
                op == "execute"
                and arguments.get("action") == "upload"
                or op == "file"
                and arguments.get("action") == "choose"
            )
            rpc_timeout = (
                60 + MAX_FILE_BYTES / (256 * 1024) if uploading else 140 if code_execution else 55
            )
            async with asyncio.timeout(rpc_timeout):
                started = monotonic()
                self.worker.stdin.write(json.dumps({"op": op, **values}).encode() + b"\n")
                await self.worker.stdin.drain()
                raw = await self.worker.stdout.readline()
                roundtrip_ms = max(0, (monotonic() - started) * 1000)
                response = json.loads(raw)
            if op == "execute":
                elapsed_ms = response.get("elapsedMs")
                metrics = response.get("metrics")
                # Optional private diagnostics must not affect the operation's outcome.
                if not (type(elapsed_ms) in (int, float) and 0 <= elapsed_ms <= rpc_timeout * 1000):
                    elapsed_ms = None
                if not (
                    isinstance(metrics, dict)
                    and set(metrics)
                    <= {"settleMs", "settleOutcome", "snapshotMs", "snapshotCharacters"}
                    and metrics.get("settleOutcome", "settled")
                    in {"settled", "network", "loading", "pageActivity", "renderer"}
                    and all(
                        type(metrics[key]) in (int, float)
                        and 0 <= metrics[key] <= rpc_timeout * 1000
                        for key in {"settleMs", "snapshotMs"} & metrics.keys()
                    )
                    and type(metrics.get("snapshotCharacters", 0)) is int
                    and 0 <= metrics.get("snapshotCharacters", 0) <= MAX_FILE_BYTES
                ):
                    metrics = {}
                with contextlib.suppress(ValueError):
                    args = BrowserExecuteArguments.model_validate(values.get("args"))
                    browser_id = (
                        BrowserIdArguments(browserId=self.browser_id).browser_id
                        if self.browser_id is not None
                        else None
                    )
                    logger.info(
                        "Browser execution latency: method=integration.browser.execute "
                        "action=%s browser_id=%s pipe_roundtrip_ms=%.3f worker_elapsed_ms=%s "
                        "worker_phases=%s",
                        args.action,
                        browser_id,
                        roundtrip_ms,
                        elapsed_ms,
                        metrics,
                    )
            if not response["ok"]:
                code = BrowserStatus(state="error", errorCode=response["error"]).error_code
                logger.warning("Browser worker operation failed: %s", code)
                if op == "start":
                    stage = response.get("stage")
                    logger.warning(
                        "Browser startup failed: stage=%s profile=%s",
                        stage if stage in {"storage", "chromium", "page"} else "unknown",
                        "session" if values.get("sessionId") else "temporary",
                    )
                raise AgentError(code, "Browser worker operation failed")
            if op == "file":
                return BROWSER_FILE_RESULT.validate_python(response["result"]).model_dump(
                    by_alias=True, exclude_none=True
                )
            if op == "files":
                return BrowserFilesResult.model_validate(response["result"]).model_dump(
                    by_alias=True, exclude_none=True
                )
            if op == "execute":
                return BrowserActionResult.model_validate(response["result"]).model_dump(
                    by_alias=True
                )
            if op == "clipboard":
                return BrowserClipboardResult.model_validate(response["result"]).model_dump()
            if op == "navigation":
                return BrowserNavigationResult.model_validate(response["result"]).model_dump(
                    by_alias=True
                )
            if op == "resize":
                return BrowserResizeResult.model_validate(response["result"]).model_dump()
            if op == "control":
                return BrowserFileOkResult.model_validate(response["result"]).model_dump()
            return response["result"]
        except (
            TimeoutError,
            json.JSONDecodeError,
            ValueError,
            OSError,
            KeyError,
            TypeError,
        ) as exc:
            reason = (
                "timeout"
                if isinstance(exc, TimeoutError)
                else "invalidJson"
                if isinstance(exc, json.JSONDecodeError)
                else "transport"
                if isinstance(exc, OSError)
                else "invalidResponse"
            )
            logger.warning("Browser worker RPC failed: operation=%s reason=%s", op, reason)
            await self.close()
            raise AgentError("browser.outcomeUnknown", "Browser worker outcome is unknown") from exc
        except asyncio.CancelledError:
            # Never let the next RPC consume a cancelled operation's response.
            await self.close()
            raise

    async def close(self, *, stop_setup: bool = False) -> None:
        if stop_setup and self.setup is not None:
            if self.setup.exit_code is None:
                await self.stop_installation()
            if self.setup_task is not None:
                await self.setup_task
        closing = getattr(self, "_close_task", None)
        if closing is None or closing.done():
            process = self.worker
            views, self.view_tasks = self.view_tasks, set()
            self.browser_id = None
            self.view_endpoint = None

            async def close() -> None:
                for view in views:
                    view.cancel()
                if process is not None:
                    await self.stop_worker(process)
                    self.worker = None
                if views:
                    await asyncio.wait(views, timeout=1)

            closing = self._close_task = asyncio.create_task(close())
        # RPC cancellation and connection teardown may close the same worker concurrently.
        cancelled = False
        while not closing.done():
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                cancelled = True
        closing.result()
        if cancelled:
            raise asyncio.CancelledError

    async def stop_installation(self) -> None:
        await self.terminal._terminate(self.setup)

    async def stop_worker(self, process) -> None:
        try:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 12)
        finally:
            # Reap descendants only after the worker's 10-second cleanup budget.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await asyncio.wait_for(process.wait(), 1)

    async def status(self) -> dict:
        if not self.supported:
            return BrowserStatus(state="unsupported", errorCode="browser.unsupported").model_dump(
                by_alias=True
            )
        if self.setup is not None and self.setup.exit_code is None:
            return BrowserStatus(state="installing", setupId=self.setup.terminal_id).model_dump(
                by_alias=True
            )
        if self.setup is not None and self.setup.exit_code != 0:
            return BrowserStatus(
                state="error", setupId=self.setup.terminal_id, errorCode="browser.setupFailed"
            ).model_dump(by_alias=True)
        if missing := self.missing_python_packages():
            return BrowserStatus(
                state="missing",
                missing=missing,
                errorCode="browser.dependenciesMissing",
            ).model_dump(by_alias=True)
        if self.worker is not None:
            try:
                if (await self.rpc("health"))["ok"]:
                    return self.last_status.model_dump(by_alias=True)
            except AgentError:
                pass
            await self.close()
        try:
            root = self.runtime_root(self.storage())
            await self.spawn(root)
            started = await self.rpc("start")
            started.pop("viewEndpoint", None)
            self.last_status = BrowserStatus.model_validate(started)
        except KeyError:
            self.last_status = BrowserStatus(
                state="missing", missing=["runtimeUser"], errorCode="browser.dependenciesMissing"
            )
        except AgentError as exc:
            self.last_status = BrowserStatus(state="error", errorCode=exc.code)
        finally:
            await self.close()
        self.last_status.setup_id = self.setup.terminal_id if self.setup else None
        return self.last_status.model_dump(by_alias=True)

    async def run_setup_output(self, entry) -> None:
        with self.hold_setup_awake():
            await self.setup_output(entry)

    async def setup_output(self, entry) -> None:
        try:
            while chunk := await self.terminal._read_fd(entry):
                async with entry.condition:
                    entry.buffer.extend(chunk)
                    self.setup_offset += len(chunk)
                    del entry.buffer[:-MAX_BUFFER_BYTES]
                    entry.condition.notify_all()
        finally:
            entry.eof = True
            self.terminal._close_fd(entry)
            async with entry.condition:
                entry.condition.notify_all()
        if entry.wait_task is not None:
            await asyncio.shield(entry.wait_task)

    async def start_setup(self, owner_id: str) -> dict:
        if not self.supported:
            raise AgentError("browser.unsupported", "Browser host is unsupported")
        if self.setup is not None and self.setup.exit_code is None:
            return await self.status()
        if self.worker is not None:
            raise AgentError("browser.busy", "Browser runtime is active")
        if self.setup_task is not None:
            await self.setup_task
        environment = self.setup_environment()
        environment.update(
            MATOLOOP_BROWSER_DATA_DIR=str(self.config.data_dir),
            MATOLOOP_BROWSER_ROOT=str(self.storage(owner_id)),
            MATOLOOP_BROWSER_INSTALLATION=str(self.installation),
        )
        self.setup_offset = 0
        self.setup = await self.launch_setup(environment)
        self.setup_task = asyncio.create_task(self.run_setup_output(self.setup))
        return await self.status()

    def setup_environment(self) -> dict[str, str]:
        environment = {
            "HOME": str(Path.home()),
            "PATH": BROWSER_PATH,
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "MATOLOOP_BROWSER_EXECUTABLE": sys.executable,
            "MATOLOOP_BROWSER_FROZEN": "1" if getattr(sys, "frozen", False) else "0",
            "MATOLOOP_AGENT_CONTAINER": "1" if self.container else "0",
            **integrated_environment(),
        }
        if not self.private and not self.container:
            uv = self.config.data_dir.parent / "tools/bin/uv"
            environment["MATOLOOP_BROWSER_UV_EXECUTABLE"] = str(
                uv if uv.is_file() else shutil.which("uv") or "uv"
            )
        return environment

    async def launch_setup(self, environment: dict[str, str]):
        # This entry is deliberately not registered with disconnect-scoped terminals.
        script = Path(__file__).with_name("browser-setup.sh")
        return self.terminal._spawn(
            str(uuid4()),
            [str(Path("/bin/bash").resolve()), str(script)],
            self.terminal.home,
            24,
            100,
            environment,
        )

    async def setup_io(self, action: str, args) -> dict:
        entry = self.setup
        if entry is None or entry.terminal_id != args.setup_id:
            raise AgentError("browser.invalidTarget", "Setup identifier is unavailable")
        if action == "setupwrite":
            await self.terminal._write(entry, base64.b64decode(args.data, validate=True))
            return {"ok": True}
        if action == "setupresize":
            try:
                self.terminal._resize(entry, args.rows, args.columns)
            except AgentError as exc:
                if exc.code != "terminal.closed":
                    raise
            return {"ok": True}
        async with entry.condition:
            if args.offset >= self.setup_offset and not entry.eof and args.wait_seconds:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(entry.condition.wait(), args.wait_seconds)
            start = max(min(args.offset, self.setup_offset), self.setup_offset - len(entry.buffer))
            index = start - (self.setup_offset - len(entry.buffer))
            data = bytes(entry.buffer[index : index + args.max_bytes])
        return BrowserSetupReadResult(
            data=base64.b64encode(data).decode("ascii"),
            offset=start + len(data),
            running=entry.exit_code is None,
            exitCode=entry.exit_code,
        ).model_dump(by_alias=True)

    async def view_connection(self, endpoint):
        return await asyncio.open_unix_connection(endpoint["socket"])

    async def relay(self, endpoint, relay_id: str, relay_token: str, ready) -> None:
        url = (
            self.config.backend_url.removesuffix("/execution-agents/connect")
            + f"/browser-relay/{relay_id}"
        )
        writer = None
        tasks = []
        try:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": f"Bearer {relay_token}"},
                max_size=1024 * 1024,
                max_queue=4,
                compression=None,
                open_timeout=10,
                proxy=None,
            ) as websocket:
                reader, writer = await self.view_connection(endpoint)
                ready.set_result(True)

                async def outbound():
                    while chunk := await reader.read(65_536):
                        await websocket.send(chunk)

                async def inbound():
                    async for chunk in websocket:
                        if not isinstance(chunk, bytes):
                            raise ValueError("Binary relay required")
                        writer.write(chunk)
                        await writer.drain()

                tasks = [asyncio.create_task(outbound()), asyncio.create_task(inbound())]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except Exception:
            if not ready.done():
                ready.set_result(False)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if writer is not None:
                writer.close()
                with contextlib.suppress(ConnectionError):
                    await writer.wait_closed()
            if not ready.done():
                ready.set_result(False)

    async def stage_upload(self, args) -> dict:
        if self.filesystem is None:
            raise AgentError("browser.actionFailed", "Filesystem is unavailable")
        export = self.filesystem.open_export(args.path)
        handle, size, _ = export.__enter__()
        file_id = None
        try:
            if size > MAX_FILE_BYTES:
                raise AgentError("browser.fileTooLarge", "Browser file is too large")
            staged = await self.rpc(
                "file",
                args={
                    "browserId": args.browser_id,
                    "action": "begin",
                    "filename": Path(args.path).name,
                    "size": size,
                },
            )
            file_id = staged["fileId"]
            offset = 0
            while data := handle.read(65_536):
                staged = await self.rpc(
                    "file",
                    args={
                        "browserId": args.browser_id,
                        "action": "write",
                        "fileId": file_id,
                        "offset": offset,
                        "data": base64.b64encode(data).decode("ascii"),
                    },
                )
                offset = staged["offset"]
            return await self.rpc(
                "file",
                args={"browserId": args.browser_id, "action": "finish", "fileId": file_id},
            )
        except BaseException:
            if file_id is not None:
                with contextlib.suppress(AgentError):
                    await self.rpc(
                        "file",
                        args={
                            "browserId": args.browser_id,
                            "action": "delete",
                            "fileId": file_id,
                        },
                    )
            raise
        finally:
            export.__exit__(None, None, None)

    async def dispatch(self, operation: str, args) -> dict:
        action = operation.rsplit(".", 1)[-1]
        try:
            if action.startswith("setup") and action != "setup":
                return await self.setup_io(action, args)
            if action == "view":
                # The endpoint belongs to this worker even while its command pipe is busy.
                endpoint = self.view_endpoint
                if (
                    endpoint is None
                    or args.browser_id != self.browser_id
                    or self.worker is None
                    or self.worker.returncode is not None
                ):
                    raise AgentError("browser.notConnected", "Browser viewer is unavailable")
                ready = asyncio.get_running_loop().create_future()
                view = asyncio.create_task(
                    self.relay(endpoint, args.relay_id, args.relay_token, ready)
                )
                self.view_tasks.add(view)
                view.add_done_callback(self.view_tasks.discard)
                try:
                    if not await asyncio.shield(ready) or self.view_endpoint is not endpoint:
                        raise AgentError("browser.notConnected", "Browser relay could not connect")
                except BaseException:
                    view.cancel()
                    raise
                return {"ok": True, "protocol": "page-stream-v1"}
            async with self.lock:
                if action == "close" and args.browser_id == self.browser_id:
                    session_id = self.session_id
                    await self.close()
                    if session_id and not getattr(args, "preserve_tabs", False):
                        checkpoint = tab_checkpoint(self.runtime_root(self.storage()), session_id)
                        delete_tabs(checkpoint)
                    return {"ok": True}
                if self.worker is not None and self.worker.returncode is not None:
                    await self.close()
                if action == "status":
                    return await self.status()
                if not self.supported:
                    raise AgentError("browser.unsupported", "Browser host is unsupported")
                if action == "setup":
                    return await self.start_setup(args.owner_id)
                if action in {"open", "openview"}:
                    root = self.storage(args.owner_id)
                    if self.setup and self.setup.exit_code is None:
                        raise AgentError("browser.busy", "Browser setup is active")
                    if self.worker:
                        if (
                            self.browser_id == args.browser_id
                            and self.session_id == args.session_id.lower()
                            and (await self.rpc("health"))["ok"]
                        ):
                            return {"browserId": self.browser_id, "protocol": "chat-browser-v1"}
                        raise AgentError("browser.busy", "Another browser is active")
                    try:
                        worker_root = self.runtime_root(root)
                        checkpoint = tab_checkpoint(worker_root, args.session_id)
                        restore = isinstance(args, BrowserOpenViewArguments)
                        tabs, active = read_tabs(checkpoint) if restore else ([], 0)
                        if restore and args.recover_only and not tabs:
                            raise AgentError("browser.notConnected", "No saved browser tabs")
                        if args.persist_profile:
                            self.runtime_directory(session_profile(worker_root, args.session_id))
                        await self.spawn(worker_root)
                        offer = None
                        if restore and not self.container:
                            offer = desktop_offer(self.config, args.session_id)
                        started = await self.rpc(
                            "start",
                            **({"desktop": offer} if offer else {}),
                            colorScheme=args.color_scheme,
                            sessionId=args.session_id,
                            persistProfile=args.persist_profile,
                            tabs=tabs,
                            active=active,
                            deferRestore=restore and args.defer_restore,
                        )
                        restored_tabs = started.pop("restoredTabs", 0)
                        restore_incomplete = started.pop("restoreIncomplete", False)
                        restore_pending = started.pop("restorePending", False)
                        self.view_endpoint = started.pop("viewEndpoint", None)
                        self.last_status = BrowserStatus.model_validate(started)
                        if self.last_status.state != "ready":
                            raise AgentError(
                                self.last_status.error_code or "browser.notReady",
                                "Browser is not ready",
                            )
                        self.browser_id = args.browser_id
                        self.session_id = args.session_id.lower()
                    except BaseException:
                        await self.close()
                        raise
                    return {
                        "browserId": self.browser_id,
                        "protocol": "chat-browser-v1",
                        **({"restoredTabs": restored_tabs} if restored_tabs else {}),
                        **({"restoreIncomplete": True} if restore_incomplete else {}),
                        **({"restorePending": True} if restore_pending else {}),
                    }
                if action == "close" and self.browser_id is None:
                    return {"ok": True}
                if args.browser_id != self.browser_id:
                    raise AgentError("browser.notConnected", "Browser identifier is unavailable")
                if action == "files":
                    return await self.rpc("files")
                if action == "control" and args.restore_tabs:
                    return {"ok": True, **await self.rpc("restore")}
                if action == "upload":
                    return await self.stage_upload(args)
                if action in {"resize", "navigation"}:
                    # Drain the response under the same lock even if a viewer disappears.
                    # Cancelling this pipe RPC would otherwise close the live browser.
                    pending = asyncio.create_task(
                        self.rpc(action, args=args.model_dump(by_alias=True, exclude_unset=True))
                    )
                    try:
                        return await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        while not pending.done():
                            with contextlib.suppress(asyncio.CancelledError):
                                await asyncio.shield(pending)
                        pending.result()
                        raise
                return await self.rpc(
                    action, args=args.model_dump(by_alias=True, exclude={"restore_tabs"})
                )
        except AgentError as exc:
            if exc.code.startswith("browser.") or (
                action == "publish" and exc.code == "path.exists"
            ):
                raise
            raise AgentError("browser.actionFailed", "Browser operation failed") from None
        except Exception:
            logger.error("Browser operation failed")
            raise AgentError("browser.actionFailed", "Browser operation failed") from None


@dataclass
class _Setup:
    terminal_id: str
    process: asyncio.subprocess.Process
    buffer: bytearray = field(default_factory=bytearray)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    eof: bool = False

    @property
    def exit_code(self) -> int | None:
        return self.process.returncode


class NativeBrowserRuntime(BrowserRuntime):
    """Non-interactive setup and authenticated loopback views on macOS and Windows."""

    def setup_environment(self) -> dict[str, str]:
        environment, _ = self.environment()
        network = (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "NODE_EXTRA_CA_CERTS",
            "UV_NATIVE_TLS",
            "PLAYWRIGHT_DOWNLOAD_HOST",
            "PLAYWRIGHT_CHROMIUM_DOWNLOAD_HOST",
        )
        if sys.platform == "win32":
            network += ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
        environment.update({key: os.environ[key] for key in network if key in os.environ})
        environment["PLAYWRIGHT_SKIP_BROWSER_GC"] = "1"
        return environment

    def runtime_directory(self, path: Path, *, create: bool = True) -> None:
        self.storage_directory(path, create=create)

    async def stop_installation(self) -> None:
        await self.stop_worker(self.setup.process)

    async def setup_output(self, entry) -> None:
        try:
            while chunk := await entry.process.stdout.read(65_536):
                async with entry.condition:
                    entry.buffer.extend(chunk)
                    self.setup_offset += len(chunk)
                    del entry.buffer[:-MAX_BUFFER_BYTES]
                    entry.condition.notify_all()
            await entry.process.wait()
        finally:
            entry.eof = True
            async with entry.condition:
                entry.condition.notify_all()

    async def launch_setup(self, environment: dict[str, str]) -> _Setup:
        process = await asyncio.create_subprocess_exec(
            *browser_command("browser-setup"),
            **self.worker_options(),
            env=environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        return _Setup(str(uuid4()), process)

    async def setup_io(self, action: str, args) -> dict:
        if self.setup is None or self.setup.terminal_id != args.setup_id:
            raise AgentError("browser.invalidTarget", "Setup identifier is unavailable")
        if action == "setupwrite":
            raise AgentError("browser.invalidTarget", "Native browser setup is non-interactive")
        if action == "setupresize":
            return {"ok": True}
        return await super().setup_io(action, args)

    async def view_connection(self, endpoint):
        port, token = endpoint["port"], bytes.fromhex(endpoint["token"])
        if type(port) is not int or not 1 <= port <= 65535 or len(token) != 32:
            raise AgentError("browser.notConnected", "Invalid local browser endpoint")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            async with asyncio.timeout(5):
                writer.write(token)
                await writer.drain()
                if await reader.readexactly(1) != b"\x01":
                    raise AgentError("browser.notConnected", "Browser authentication failed")
        except BaseException:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()
            raise
        return reader, writer


class BrowserManager(BrowserRuntime):
    """Route each chat's opaque browser ID to its own disposable worker."""

    runtime_class = BrowserRuntime

    def __init__(self, config, terminal, filesystem=None):
        super().__init__(config, terminal, filesystem)
        self.runtimes: dict[str, BrowserRuntime] = {}
        self._session_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._next_tab_cleanup = 0.0

    def prune_tab_checkpoints(self) -> None:
        now = monotonic()
        if now < self._next_tab_cleanup:
            return
        self._next_tab_cleanup = now + 3600
        if not (self.config.data_dir / "tools" / "browser").exists():
            return
        try:
            prune_tabs(self.runtime_root(self.storage()))
        except (OSError, AgentError):
            logger.warning("Browser tab checkpoints could not be pruned")

    @property
    def is_busy(self) -> bool:
        return bool(self.runtimes) or super().is_busy

    def session_runtime(self, session_id: str) -> tuple[str, BrowserRuntime] | None:
        for key, runtime in self.runtimes.items():
            if runtime.session_id == session_id:
                return key, runtime
        return None

    def profile_on_disk(self, root: Path, session_id: str, *, delete: bool) -> bool:
        try:
            worker_root = self.runtime_root(root, create=False)
        except FileNotFoundError:
            return False
        profile = session_profile(worker_root, session_id)
        checkpoint = tab_checkpoint(worker_root, session_id)
        try:
            self.runtime_directory(profile, create=False)
        except FileNotFoundError:
            exists = False
        else:
            exists = True
        has_tabs = checkpoint_exists(checkpoint)
        if not delete:
            return exists or has_tabs or any(worker_root.glob(f".{checkpoint.name}-*"))
        if exists:
            # rmtree does not follow directory symlinks or Windows junctions.
            shutil.rmtree(profile)
        delete_tabs(checkpoint)
        return False

    async def profile(self, args: BrowserProfileArguments, session_id: str) -> dict:
        try:
            if not self.supported:
                raise AgentError("browser.unsupported", "Browser host is unsupported")
            bound = self.session_runtime(session_id)
            root = None
            try:
                root = self.storage(create=False)
                self.check_storage_binding(root, args.owner_id, create=False)
            except FileNotFoundError:
                if bound is not None or (
                    root is not None and self.profile_on_disk(root, session_id, delete=False)
                ):
                    raise AgentError(
                        "browser.profileOwnerMismatch", "Browser binding is missing"
                    ) from None
                return {"exists": False}
            if args.action == "status":
                if bound is not None:
                    _, runtime = bound
                    if runtime.browser_id is not None and runtime.worker.returncode is None:
                        return {"exists": True}
                return {"exists": self.profile_on_disk(root, session_id, delete=False)}
            if bound is not None:
                key, runtime = bound
                async with runtime.lock:
                    await runtime.close()
                    if self.runtimes.get(key) is runtime:
                        self.runtimes.pop(key)
            removal = asyncio.create_task(
                asyncio.to_thread(self.profile_on_disk, root, session_id, delete=True)
            )
            try:
                return {"exists": await asyncio.shield(removal)}
            except asyncio.CancelledError:
                # Keep the session lock until deletion stops touching its files.
                while not removal.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(removal)
                removal.result()
                raise
        except AgentError as exc:
            if exc.code.startswith("browser."):
                raise
            raise AgentError("browser.actionFailed", "Browser profile operation failed") from None
        except Exception:
            raise AgentError("browser.actionFailed", "Browser profile operation failed") from None

    async def dispatch(self, operation: str, args) -> dict:
        action = operation.rsplit(".", 1)[-1]
        if action.startswith("setup") or action == "status":
            if self.runtimes:
                if action == "status":
                    return await next(iter(self.runtimes.values())).dispatch(operation, args)
                if action == "setup":
                    raise AgentError("browser.busy", "Browser runtime is active")
            return await super().dispatch(operation, args)
        if action in {"profile", "open", "openview"}:
            session_id = args.session_id.lower()
            lock = self._session_locks.setdefault(session_id, asyncio.Lock())
            async with lock:
                if action == "profile":
                    return await self.profile(args, session_id)
                if (bound := self.session_runtime(session_id)) and bound[0] != args.browser_id:
                    key, runtime = bound
                    async with runtime.lock:
                        if runtime.browser_id is not None and runtime.worker.returncode is None:
                            raise AgentError("browser.busy", "Another browser is active")
                        # Reap the old worker group before opening the same persistent profile.
                        await runtime.close()
                        if self.runtimes.get(key) is runtime:
                            self.runtimes.pop(key)
                return await self.dispatch_runtime(operation, action, args, session_id=session_id)
        return await self.dispatch_runtime(operation, action, args)

    async def dispatch_runtime(self, operation: str, action: str, args, *, session_id=None) -> dict:
        async with self.lock:
            runtime = self.runtimes.get(args.browser_id)
            if runtime is None:
                if action == "close":
                    return {"ok": True}
                if action not in {"open", "openview"}:
                    raise AgentError("browser.notConnected", "Browser identifier is unavailable")
                if len(self.runtimes) >= 8 or (self.setup and self.setup.exit_code is None):
                    raise AgentError("browser.busy", "Browser runtime capacity is unavailable")
                runtime = self.runtime_class(self.config, self.terminal, self.filesystem)
                runtime.installation, runtime.container = self.installation, self.container
                runtime.session_id = session_id
                self.runtimes[args.browser_id] = runtime
            elif session_id is not None and runtime.session_id != session_id:
                raise AgentError("browser.bindingChanged", "Browser belongs to another chat")
            runtime.pending_dispatches += 1
        try:
            return await runtime.dispatch(operation, args)
        finally:
            # A queued same-ID open can reuse this runtime after the close releases its lock.
            runtime.pending_dispatches -= 1
            if (
                not runtime.pending_dispatches
                and runtime.worker is None
                and self.runtimes.get(args.browser_id) is runtime
            ):
                self.runtimes.pop(args.browser_id, None)

    async def close(self, *, stop_setup: bool = False) -> None:
        runtimes, self.runtimes = self.runtimes, {}
        await asyncio.gather(
            super().close(stop_setup=stop_setup),
            *(runtime.close() for runtime in runtimes.values()),
        )


async def finish_setup(manager_type=BrowserManager, *, install_packages: bool = False) -> int:
    """Install the optional worker, then probe it in a disposable profile on every platform."""
    from .config import AgentConfig

    data = Path(os.environ["MATOLOOP_BROWSER_DATA_DIR"])
    config = AgentConfig.model_validate({"homeDirectory": data})
    config._data_directory = data
    manager = manager_type(config, None)
    manager.installation = Path(os.environ["MATOLOOP_BROWSER_INSTALLATION"])
    try:
        profile = Path(os.environ["MATOLOOP_BROWSER_ROOT"])
        root = manager.runtime_root(profile.resolve() if sys.platform == "darwin" else profile)
        if not manager.container:
            if isinstance(manager, NativeBrowserRuntime):
                environment = manager.setup_environment()
                if install_packages and not manager.private:
                    command = manager.source_install_command()
                    if await manager.run_installer(command, environment):
                        raise AgentError(
                            "browser.setupFailed", "Browser package installation failed"
                        )
            else:
                environment, _ = manager.environment()
                environment["HOME"] = str(root)
            await manager.install_chromium(environment)
        print("Starting the sandboxed browser runtime check.", flush=True)
        await manager.spawn(root, setup_probe=True)
        started = await manager.rpc("start")
        started.pop("viewEndpoint", None)
        status = BrowserStatus.model_validate(started)
        if status.state != "ready":
            raise AgentError(status.error_code or "browser.notReady", "Browser probe failed")
        print(f"Chromium: {status.browser_version}", flush=True)
        print(f"Playwright: {status.playwright_version}", flush=True)
        print("Browser is ready.", flush=True)
        return 0
    except Exception:
        print("Browser setup or startup check failed.", flush=True)
        traceback.print_exc()
        return 1
    finally:
        await manager.close()

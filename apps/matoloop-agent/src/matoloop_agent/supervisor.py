"""Linux container launcher. Only this process reads the provisioning volume."""

import fcntl
import grp
import json
import logging
import os
import pwd
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter

from .config import UUID_PATTERN, ConnectionConfig
from .integrated_idle import live_uid, other_processes
from .strict_json import decode_json

HOME = Path("/home")
PROVISIONING = Path("/provisioning")
FIRST_UID = 10001
logger = logging.getLogger(__name__)


def _canonical(value: str) -> str:
    if value != value.lower():
        raise ValueError("Expected a canonical UUID")
    return value


Identifier = Annotated[str, Field(pattern=UUID_PATTERN), AfterValidator(_canonical)]


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    user_id: Identifier = Field(alias="userId")
    agent_id: Identifier = Field(alias="agentId")
    idle_seconds: int = Field(default=1800, alias="idleSeconds", ge=0, le=604800)
    wake: bool = False
    token: str | None = Field(
        default=None, alias="pairingToken", pattern=r"^[!-~]+$", max_length=4096, repr=False
    )


_manifest = TypeAdapter(list[Assignment])
_allocations = TypeAdapter(dict[Identifier, Annotated[int, Field(ge=FIRST_UID, le=2**31 - 1)]])


def _check_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Unsafe supervisor directory")


def _private_file(path: Path, *, create: bool = False) -> int:
    flags = os.O_WRONLY | os.O_CREAT if create else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o077
        or info.st_nlink > 1  # An atomic manifest replacement can unlink our open inode.
    ):
        os.close(fd)
        raise ValueError("Unsafe supervisor file")
    return fd


def read_assignments() -> dict[str, Assignment]:
    with os.fdopen(_private_file(PROVISIONING / "agents.json"), "rb") as stream:
        agents = _manifest.validate_python(decode_json(stream.read()), strict=True)
    by_user = {agent.user_id: agent for agent in agents}
    if len(by_user) != len(agents) or len({agent.agent_id for agent in agents}) != len(agents):
        raise ValueError("Duplicate assignment")
    return by_user


def _heartbeat() -> None:
    fd = _private_file(PROVISIONING / "heartbeat", create=True)
    try:
        os.utime(fd)
    finally:
        os.close(fd)


class Accounts:
    """Append-only ownership ledger, independent of the container's ephemeral /etc."""

    def __init__(self, home_fd: int) -> None:
        self.home_fd = home_fd
        self.path = HOME / ".matoloop-uids.json"
        try:
            fd = _private_file(self.path)
        except FileNotFoundError:
            self.ids: dict[str, int] = {}
        else:
            with os.fdopen(fd, "rb") as stream:
                self.ids = _allocations.validate_python(decode_json(stream.read()), strict=True)
        known = {f"mato{uid}" for uid in self.ids.values()}
        if len(known) != len(self.ids) or any(
            path.name not in known for path in HOME.glob("mato[0-9]*")
        ):
            raise ValueError("Missing or inconsistent account ledger")

    def _allocate(self, user_id: str) -> int:
        # The standalone image may already reserve 10001 for matoloop-browser.
        reserved = {entry.pw_uid for entry in pwd.getpwall()}
        reserved.update(entry.gr_gid for entry in grp.getgrall())
        uid = max(self.ids.values(), default=FIRST_UID - 1) + 1
        while uid in reserved:
            uid += 1
        updated = {**self.ids, user_id: uid}
        fd, temporary = tempfile.mkstemp(dir=HOME)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(json.dumps(updated).encode())
                stream.flush()
                os.fsync(fd)
            os.replace(temporary, self.path)
            os.fsync(self.home_fd)
            self.ids = updated
        finally:
            Path(temporary).unlink(missing_ok=True)
        return uid

    def prepare(self, user_id: str) -> int:
        uid = self.ids.get(user_id) or self._allocate(user_id)
        name = f"mato{uid}"
        home = HOME / name
        # Never populate a home as root, run login scripts or copy /etc/skel.
        groups = [g for g in grp.getgrall() if g.gr_gid == uid or g.gr_name == name]
        users = [u for u in pwd.getpwall() if u.pw_uid == uid or u.pw_name == name]
        if any(g.gr_gid != uid or g.gr_name != name or g.gr_mem for g in groups) or any(
            u.pw_uid != uid or u.pw_gid != uid or u.pw_name != name or u.pw_dir != str(home)
            for u in users
        ):
            raise ValueError("Conflicting Linux account")
        if not groups:
            _account_command("/usr/sbin/groupadd", "-g", str(uid), name)
        if not users:
            _account_command(
                "/usr/sbin/useradd",
                "--no-create-home",
                "--no-user-group",
                "--no-log-init",
                f"--uid={uid}",
                f"--gid={uid}",
                f"--home-dir={home}",
                "--shell=/bin/sh",
                name,
            )
        try:
            home.mkdir(mode=0o700)
        except FileExistsError:
            info = home.lstat()
            if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (uid, uid):
                raise ValueError("Unsafe home directory") from None
        else:
            os.chown(home, uid, uid, follow_symlinks=False)
        return uid


def _account_command(*args: str) -> None:
    subprocess.run(
        args,
        check=True,
        cwd="/",
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        stdin=subprocess.DEVNULL,
    )


def launch(uid: int, agent: Assignment, backend_url: str) -> subprocess.Popen:
    name = f"mato{uid}"
    home = HOME / name
    environment = {
        "HOME": str(home),
        "USER": name,
        "LOGNAME": name,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "MATOLOOP_AGENT_CONTAINER": "1",
        "MATOLOOP_AGENT_INTEGRATED": "1",
        "MATOLOOP_AGENT_BACKEND_URL": backend_url,
        "MATOLOOP_AGENT_ID": agent.agent_id,
        **dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(home / "tmp")),
    }
    if agent.token:
        environment["MATOLOOP_AGENT_PAIRING_TOKEN"] = agent.token
    return subprocess.Popen(
        [sys.executable, "-I", "-m", "matoloop_agent.integrated"],
        cwd="/",
        env=environment,
        user=uid,
        group=uid,
        extra_groups=[],
        umask=0o077,
        stdin=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )


def _kill_remaining(uids: set[int]) -> set[int]:
    # Pin before reading the UID. Re-scan on the next tick to catch concurrent forks.
    found = set()
    for path in other_processes():
        with suppress(FileNotFoundError, ProcessLookupError):
            fd = os.pidfd_open(int(path.name))
            try:
                uid = live_uid(path)
                if uid in uids:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                    found.add(uid)
            finally:
                os.close(fd)
    return found


@dataclass
class Worker:
    assignment: Assignment
    process: subprocess.Popen
    sent_idle_seconds: int | None = None

    def update(self, assignment: Assignment) -> None:
        self.assignment = assignment
        seconds = assignment.idle_seconds
        stream = self.process.stdin
        if self.sent_idle_seconds == seconds or stream is None or stream.closed:
            return
        try:
            os.set_blocking(stream.fileno(), False)
            # Below PIPE_BUF, an unbuffered write is atomic or returns None. Retry next tick.
            if stream.write(f"{seconds}\n".encode()):
                self.sent_idle_seconds = seconds
        except BrokenPipeError:
            # The worker may already be shutting down. Let poll() handle its exit.
            stream.close()
        except OSError:
            logger.error("Could not update integrated agent idle timeout")


class Supervisor:
    def __init__(self, accounts: Accounts, backend_url: str) -> None:
        self.accounts = accounts
        self.backend_url = backend_url
        self.running: dict[str, Worker] = {}
        self.stopping: dict[int, subprocess.Popen] = {}

    def reconcile(self, desired: dict[str, Assignment]) -> None:
        for user, worker in list(self.running.items()):
            old, process = worker.assignment, worker.process
            new = desired.get(user)
            if (
                process.poll() is not None
                or not new
                or old.agent_id != new.agent_id
                or (new.token and new.token != old.token)
            ):
                self.stopping[self.accounts.ids[user]] = process
                del self.running[user]
                if process.stdin is not None:
                    process.stdin.close()
        if self.stopping:
            remaining = _kill_remaining(set(self.stopping))
            for uid, process in list(self.stopping.items()):
                if process.poll() is not None and uid not in remaining:
                    del self.stopping[uid]
        for user, agent in desired.items():
            if user not in self.running:
                requested = agent.wake or agent.idle_seconds == 0
                if not requested or self.accounts.ids.get(user) in self.stopping:
                    continue
                try:
                    uid = self.accounts.prepare(user)
                    self.running[user] = Worker(agent, launch(uid, agent, self.backend_url))
                except (OSError, ValueError, subprocess.SubprocessError):
                    logger.error("Could not start an integrated agent")
                    continue
            # Clearing wake or completing pairing never interrupts a live worker.
            self.running[user].update(agent)


def _serve(supervisor: Supervisor) -> None:
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    heartbeat = 0.0
    try:
        while not stop.is_set():
            if time.monotonic() >= heartbeat:
                _heartbeat()
                heartbeat = time.monotonic() + 10
            try:
                desired = read_assignments()
            except FileNotFoundError:
                desired = {}
            except (OSError, ValueError, RecursionError):
                logger.error("Invalid provisioning manifest; stopping integrated agents")
                desired = {}
            supervisor.reconcile(desired)
            # Also reap any orphaned descendants when running as PID 1.
            with suppress(ChildProcessError):
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            stop.wait(2)
    finally:
        supervisor.reconcile({})
        while supervisor.stopping:
            time.sleep(0.05)
            supervisor.reconcile({})


def main() -> None:
    if os.getuid() != 0 or os.getenv("MATOLOOP_AGENT_CONTAINER") != "1":
        raise SystemExit("The integrated supervisor requires a dedicated Linux container")
    os.umask(0o077)
    try:
        backend_url = ConnectionConfig.websocket_url(os.environ["MATOLOOP_AGENT_BACKEND_URL"])
        _check_directory(HOME)
        _check_directory(PROVISIONING)
        # A fresh Docker volume initially has mode 0755, before the backend starts.
        PROVISIONING.chmod(0o700)
        fd = os.open(HOME, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _serve(Supervisor(Accounts(fd), backend_url))
        finally:
            os.close(fd)
    except (OSError, KeyError, ValueError) as exc:
        raise SystemExit(f"Integrated supervisor unavailable ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()

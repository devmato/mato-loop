"""Linux container launcher. Only this process reads the provisioning volume."""

import fcntl
import grp
import logging
import os
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .config import UUID_PATTERN, ConnectionConfig
from .integrated_idle import live_uid, other_processes
from .strict_json import decode_json

HOME = Path("/home")
PROVISIONING = Path("/provisioning")
FIRST_UID = 10001
LOGIN_PATTERN = r"^[a-z][a-z0-9_-]{0,31}$"
logger = logging.getLogger(__name__)


def _canonical(value: str) -> str:
    if value != value.lower():
        raise ValueError("Expected a canonical UUID")
    return value


Identifier = Annotated[str, Field(pattern=UUID_PATTERN), AfterValidator(_canonical)]
Revision = Annotated[int, Field(gt=0)]


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    user_id: Identifier = Field(alias="userId")
    username: str = Field(default="", max_length=120)
    agent_id: Identifier = Field(alias="agentId")
    idle_seconds: int = Field(default=1800, alias="idleSeconds", ge=0, le=604800)
    wake: bool = False
    token: str | None = Field(
        default=None, alias="pairingToken", pattern=r"^[!-~]+$", max_length=4096, repr=False
    )
    reset_revision: Revision | None = Field(default=None, alias="resetRevision")

    @model_validator(mode="after")
    def check_reset(self):
        if "reset_revision" in self.model_fields_set and not (
            self.reset_revision and self.wake and self.token
        ):
            raise ValueError("A reset requires a revision, wake and pairing token")
        return self


class Account(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    uid: int = Field(ge=FIRST_UID, le=2**31 - 1)
    name: str = Field(pattern=LOGIN_PATTERN)
    reset_revisions: dict[Identifier, Revision] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def legacy_uid(cls, value: object) -> object:
        if isinstance(value, int):
            return {"uid": value, "name": f"mato{value}"}
        return value


_manifest = TypeAdapter(list[Assignment])
_allocations = TypeAdapter(dict[Identifier, Account])


def _login_name(username: str, uid: int, taken: set[str]) -> str:
    local = unicodedata.normalize("NFKD", username.partition("@")[0].casefold())
    plain = "".join(c for c in local if not unicodedata.combining(c))
    name = re.sub(r"[^a-z0-9_-]+", "-", plain).strip("-_")[:32]
    # Reserve the entire fallback namespace, including UIDs not yet allocated.
    if not re.fullmatch(LOGIN_PATTERN, name) or re.fullmatch(r"mato[0-9]+", name) or name in taken:
        return f"mato{uid}"
    return name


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


def _identity(account: Account) -> tuple[bool, bool, bool]:
    """Check both directions, including shared primary groups and home aliases."""
    uid, name = account.uid, account.name
    home = HOME / name
    group = False
    for g in grp.getgrall():
        if g.gr_gid == uid or g.gr_name == name:
            if group or g.gr_gid != uid or g.gr_name != name or g.gr_mem:
                raise ValueError("Conflicting Linux group")
            group = True
        elif name in g.gr_mem:
            raise ValueError("Unexpected supplementary group")
    user = False
    for u in pwd.getpwall():
        if u.pw_uid == uid or u.pw_gid == uid or u.pw_name == name or u.pw_dir == str(home):
            if user or (u.pw_uid, u.pw_gid, u.pw_name, u.pw_dir) != (uid, uid, name, str(home)):
                raise ValueError("Conflicting Linux account")
            user = True
    if user and not group:
        raise ValueError("Missing Linux group")
    try:
        info = home.lstat()
    except FileNotFoundError:
        return user, group, False
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid) != (uid, uid):
        raise ValueError("Unsafe home directory")
    return user, group, True


class Accounts:
    """Monotonic ownership ledger, independent of the container's ephemeral /etc."""

    def __init__(self, home_fd: int) -> None:
        self.home_fd = home_fd
        self.path = HOME / ".matoloop-uids.json"
        try:
            fd = _private_file(self.path)
        except FileNotFoundError:
            self.by_user: dict[str, Account] = {}
        else:
            with os.fdopen(fd, "rb") as stream:
                self.by_user = _allocations.validate_python(decode_json(stream.read()), strict=True)
        names = {account.name for account in self.by_user.values()}
        uids = {account.uid for account in self.by_user.values()}
        if len(names) != len(self.by_user) or len(uids) != len(self.by_user):
            raise ValueError("Duplicate Linux account")
        if any(p.name not in names and re.fullmatch(LOGIN_PATTERN, p.name) for p in HOME.iterdir()):
            raise ValueError("Missing or inconsistent account ledger")

    def _allocate(self, user_id: str, username: str, revisions: dict[str, int]) -> Account:
        # The standalone image may already reserve 10001 for matoloop-browser.
        users, groups = pwd.getpwall(), grp.getgrall()
        reserved = {u.pw_uid for u in users} | {g.gr_gid for g in groups}
        reserved.update(u.pw_gid for u in users)
        taken = {u.pw_name for u in users} | {g.gr_name for g in groups}
        taken.update(a.name for owner, a in self.by_user.items() if owner != user_id)
        uid = max((a.uid for a in self.by_user.values()), default=FIRST_UID - 1) + 1
        while uid in reserved or f"mato{uid}" in taken:
            uid += 1
        account = Account(
            uid=uid, name=_login_name(username, uid, taken), reset_revisions=revisions
        )
        updated = {**self.by_user, user_id: account}
        fd, temporary = tempfile.mkstemp(dir=HOME, prefix=".matoloop-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(_allocations.dump_json(updated))
                stream.flush()
                os.fsync(fd)
            os.replace(temporary, self.path)
            self.by_user = updated
            os.fsync(self.home_fd)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return account

    def reset(self, agent: Assignment) -> None:
        old = self.by_user.get(agent.user_id)
        revisions = old.reset_revisions if old else {}
        if not agent.reset_revision or agent.reset_revision <= revisions.get(agent.agent_id, 0):
            raise ValueError("Expected a fresh reset")
        if old:
            user, group, home = _identity(old)
            if home:
                # Only the unprivileged cleaner may remove contents. Never use userdel -r.
                (HOME / old.name).rmdir()
            if user:
                _account_command("/usr/sbin/userdel", old.name)
                # userdel may already have removed the private group.
                user, group, _ = _identity(old)
                if user:
                    raise ValueError("Linux account still present")
            if group:
                _account_command("/usr/sbin/groupdel", old.name)
                if _identity(old)[1]:
                    raise ValueError("Linux group still present")
        # Keep the old UID in the high-water mark until the new identity and replay
        # guard are durable together. Nothing can populate the new home before this.
        applied = {**revisions, agent.agent_id: agent.reset_revision}
        self._allocate(agent.user_id, agent.username, applied)

    def prepare(self, user_id: str, username: str) -> Account:
        account = self.by_user.get(user_id) or self._allocate(user_id, username, {})
        uid, name = account.uid, account.name
        home = HOME / name
        # Never populate a home as root, run login scripts or copy /etc/skel.
        user, group, exists = _identity(account)
        if not group:
            _account_command("/usr/sbin/groupadd", "-g", str(uid), name)
        if not user:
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
        if not exists:
            # Only publish a fully-owned directory, even if chown or the supervisor fails.
            staging = Path(tempfile.mkdtemp(dir=HOME, prefix=".matoloop-"))
            try:
                os.chown(staging, uid, uid, follow_symlinks=False)
                staging.rename(home)
            except OSError:
                staging.rmdir()
                raise
        return account


def _account_command(*args: str) -> None:
    subprocess.run(
        args,
        check=True,
        cwd="/",
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        stdin=subprocess.DEVNULL,
        timeout=10,
    )


def _check_mounts(account: Account) -> None:
    # st_dev and ismount miss same-filesystem bind mounts. The fixed /home/<login>
    # prefix never contains a mountinfo escape. Check before signalling and after drain.
    home = os.fsencode(HOME / account.name)
    with Path("/proc/self/mountinfo").open("rb") as mounts:
        for line in mounts:
            fields = line.split()
            if len(fields) < 6 or fields[4] == home or fields[4].startswith(home + b"/"):
                raise ValueError("Unsafe home mount")


def _mount_id(fd: int) -> int:
    with Path(f"/proc/self/fdinfo/{fd}").open("rb") as info:
        for line in info:
            if line.startswith(b"mnt_id:"):
                return int(line.partition(b":")[2])
    raise ValueError("Missing mount ID")


def _empty_home(fd: int, mount: int) -> None:
    # Only the owning UID can traverse mode-0700 homes in the production container.
    # Pin directories without following links, including mode-000 user directories.
    if _mount_id(fd) != mount:
        raise ValueError("Home crosses a mount boundary")
    os.chmod(f"/proc/self/fd/{fd}", 0o700)
    readable = os.open(".", os.O_DIRECTORY, dir_fd=fd)
    try:
        with os.scandir(readable) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    os.unlink(entry.name, dir_fd=fd)
                    continue
                child = os.open(entry.name, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    _empty_home(child, mount)
                finally:
                    os.close(child)
                os.rmdir(entry.name, dir_fd=fd)
    finally:
        os.close(readable)


def _clean_home(account: Account, home_fd: int) -> subprocess.Popen:
    # Large homes must not block heartbeats or other assignments. Pass no paths,
    # provisioning secrets or privileges to the isolated Python process.
    fd = os.open(account.name, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW, dir_fd=home_fd)
    try:
        info = os.fstat(fd)
        if (info.st_uid, info.st_gid) != (account.uid, account.uid):
            raise ValueError("Mismatched home owner")
        mount = _mount_id(home_fd)
        code = f"from matoloop_agent.supervisor import _empty_home; _empty_home({fd}, {mount})"
        return subprocess.Popen(
            [sys.executable, "-I", "-c", code],
            pass_fds=(fd,),
            user=account.uid,
            group=account.uid,
            extra_groups=[],
            cwd="/",
            env={},
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        os.close(fd)


def launch(account: Account, agent: Assignment, backend_url: str) -> subprocess.Popen:
    uid, name = account.uid, account.name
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
        self.stopping: dict[str, subprocess.Popen] = {}
        self.cleaning: dict[str, subprocess.Popen] = {}

    def reconcile(self, desired: dict[str, Assignment]) -> None:
        for user in dict.fromkeys([*self.running, *self.stopping, *self.cleaning, *desired]):
            try:
                self._reconcile_user(user, desired.get(user))
            except (OSError, ValueError, subprocess.SubprocessError):
                logger.error("Could not reconcile an integrated agent")

    def _reconcile_user(self, user: str, agent: Assignment | None) -> None:
        cleaner = self.cleaning.get(user)
        if cleaner:
            status = cleaner.poll()
            if status is None:
                return
            del self.cleaning[user]
            if status:
                raise ValueError("Home cleanup failed")

        existing = self.accounts.by_user.get(user)
        reset = False
        if agent and agent.reset_revision:
            applied = existing.reset_revisions.get(agent.agent_id, 0) if existing else 0
            if agent.user_id != user or agent.reset_revision < applied:
                raise ValueError("Invalid reset assignment")
            reset = agent.reset_revision > applied

        worker = self.running.get(user)
        if (
            worker
            and agent
            and not reset
            and worker.process.poll() is None
            and worker.assignment.agent_id == agent.agent_id
            and (not agent.token or agent.token == worker.assignment.token)
        ):
            # Clearing wake or completing pairing never interrupts a live worker.
            worker.update(agent)
            return

        if worker or user in self.stopping or (existing and reset):
            if not existing:
                raise ValueError("Missing worker identity")
            present, _, home = _identity(existing)
            if reset:
                _check_mounts(existing)
            if worker:
                self.stopping[user] = worker.process
                del self.running[user]
                if worker.process.stdin is not None:
                    worker.process.stdin.close()
            # Also drain detached processes when the worker is asleep. A recreated
            # container can have empty /etc, but then no live process may claim the UID.
            if present:
                if _kill_remaining({existing.uid}):
                    return
            elif any(live_uid(path) == existing.uid for path in other_processes()):
                raise ValueError("Unidentified Linux process")
            if user in self.stopping:
                if self.stopping[user].poll() is None:
                    return
                del self.stopping[user]
            if reset and home and not cleaner:
                self.cleaning[user] = _clean_home(existing, self.accounts.home_fd)
                return

        if not agent or not (agent.wake or agent.idle_seconds == 0):
            return
        if reset:
            self.accounts.reset(agent)
        account = self.accounts.prepare(user, agent.username)
        self.running[user] = Worker(agent, launch(account, agent, self.backend_url))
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
        while supervisor.stopping or supervisor.cleaning:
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

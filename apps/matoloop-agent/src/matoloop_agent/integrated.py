"""Unprivileged entry point for one supervised Linux agent."""

import logging
import os
import pwd
import stat
import tempfile
from pathlib import Path
from uuid import UUID

from .__main__ import _execute, _run
from .config import AgentConfig, ConnectionConfig
from .credentials import CredentialError


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("Invalid private directory")


def _configuration(home: Path, connection: ConnectionConfig) -> AgentConfig:
    # A replacement agent must never reuse a previous pairing or session cache.
    data = home / ".matoloop" / UUID(connection.agent_id).hex
    for path in (home, home / "tmp", home / "workspace", data.parent, data):
        _private_directory(path)
    config = AgentConfig(
        homeDirectory=home,
        backendUrl=connection.backend_url,
        agentId=connection.agent_id,
        allowInsecure=connection.allow_insecure,
        shellExecutable=Path("/bin/sh"),
        openscadExecutable=Path("/usr/bin/openscad"),
    )
    config._data_directory = data
    return config


def main() -> None:
    uid = os.getuid()
    if uid < 10001 or uid != os.getgid() or os.getgroups() or os.geteuid() != uid:
        raise SystemExit("Invalid integrated agent identity")
    os.umask(0o077)
    token = os.environ.pop("MATOLOOP_AGENT_PAIRING_TOKEN", None)
    try:
        connection = ConnectionConfig(
            backendUrl=os.environ["MATOLOOP_AGENT_BACKEND_URL"],
            agentId=os.environ["MATOLOOP_AGENT_ID"],
            allowInsecure=True,
        )
        home = Path(pwd.getpwuid(uid).pw_dir)
        config = _configuration(home, connection)
        tempfile.tempdir = str(home / "tmp")
        os.chdir(home / "workspace")
        # os.dup is non-inheritable. Restore ordinary /dev/null stdin for children.
        with os.fdopen(os.dup(0), "rb", buffering=0) as pipe, open(os.devnull, "rb") as null:
            os.dup2(null.fileno(), 0)
            # Pin both connection fields even on a restart with no pending token.
            _run(_execute("run", config, connection, token, idle_pipe=pipe))
    except (OSError, KeyError, ValueError, CredentialError) as exc:
        logging.error("Integrated agent unavailable (%s)", type(exc).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

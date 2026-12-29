"""Shared scratch directory for authorized model-side checks."""

import logging
import os
import sys
import tempfile
from pathlib import Path

from .errors import AgentError

logger = logging.getLogger(__name__)


def integrated_environment() -> dict[str, str]:
    if os.environ.get("MATOLOOP_AGENT_INTEGRATED") != "1":
        return {}
    return dict.fromkeys(("TMPDIR", "TEMP", "TMP"), os.environ["TMPDIR"])


def temporary_directory() -> str:
    base = Path(tempfile.gettempdir()) if os.name == "nt" else Path("/tmp")
    if os.environ.get("MATOLOOP_AGENT_INTEGRATED") == "1":
        base = Path(os.environ["TMPDIR"])
    elif sys.platform == "darwin":
        # TMPDIR is normally a per-user /var/folders path; canonicalize trusted
        # scratch configuration, not arbitrary user filesystem operation paths.
        base = Path(tempfile.gettempdir()).resolve()
    return (base / "mato-loop").as_posix()


def temporary_environment(
    filesystem, session_id: str, environment: dict[str, str] | None = None
) -> dict[str, str]:
    try:
        path = f"{temporary_directory()}/{session_id}"
        filesystem.mkdir(path, True, inherit_ownership=False)
    except (AgentError, OSError):
        logger.warning(
            "Shared temporary directory is unavailable; retaining the process environment"
        )
        return {}
    explicit = {name.upper() if os.name == "nt" else name for name in environment or {}}
    return {name: path for name in ("TMPDIR", "TEMP", "TMP") if name not in explicit}

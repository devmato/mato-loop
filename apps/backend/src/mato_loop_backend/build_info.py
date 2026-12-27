import json
import re
from functools import cache
from pathlib import Path

_REVISION_FILE = Path("/app/BUILD_REVISION")


def is_clean_build(revision: str, version: str) -> bool:
    return re.fullmatch(rf"[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}-{revision[:8]}", version) is not None


@cache
def component_manifest() -> dict:
    # Immutable image metadata. Local and pre-manifest builds have a single revision.
    try:
        raw = _REVISION_FILE.with_name("BUILD_COMPONENTS").read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return {}
    data = json.loads(raw) if raw else {}
    if not isinstance(data, dict) or (raw and not data):
        raise ValueError("Invalid component manifest")
    return data


@cache
def build_revision() -> str | None:
    try:
        revision = _REVISION_FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return revision if len(revision) == 40 and all(c in "0123456789abcdef" for c in revision) else None

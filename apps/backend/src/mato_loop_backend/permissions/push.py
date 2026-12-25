"""Project existing approval details into a short, complete native notification."""

import json
import re
from uuid import UUID

from mato_loop_backend.models import ApprovalRequest
from mato_loop_backend.permissions.policy import (
    _shell_command_scope,
    grant_descriptions,
    shell_action_scope,
    validated_session_grants,
)

_PROTECTED_TEXT = re.compile(
    r"\[Redacted\]|(?:^|[^\w])(?:password|passwd|passphrase|secrets?|credentials?|tokens?|"
    r"access[_-]?key|api[_-]?key|private[_-]?key|\.env|\.ssh|\.gnupg|\.aws|\.azure|\.kube|\.netrc|\.npmrc|\.pypirc)(?!\w)",
    re.IGNORECASE,
)


def _displayable(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _compact_request(approval: ApprovalRequest, details: dict[str, str], args: dict) -> list[str] | None:
    """Render only the verified original scope; never parse the localized grant description."""
    grants = validated_session_grants(approval)
    if len(grants) != 1 or grants[0].access == "read_sensitive":
        return None
    grant = grants[0]
    target = approval.payload.get("resourceDisplay")
    if not _displayable(target):
        return None
    if approval.resource_type == "shell_command":
        scope = _shell_command_scope(approval.resource_scope)
        if (not scope or not scope["analysisComplete"] or approval.payload.get("shellAnalysisComplete") is not True
                or approval.action_kind != "shell_run" or approval.payload.get("tool") != "shell_run"
                or grant.resource_type != "shell_action" or grant.access not in scope.get("requiredCategories", [])
                or set(details) != {"command", "computer", "directory"}
                or scope["currentDirectory"] != target or details["directory"] != target
                or args != {"command": details["command"]}
                or grant.resource_scope != shell_action_scope(UUID(scope["agentId"]), target, details["command"])):
            return None
        return [f"Computer: {details['computer']}", *grant_descriptions(grants), "Nebenwirkungen möglich."]

    session_file = approval.resource_type == "root_path"
    if set(details) != (set() if session_file else {"computer"}):
        return None
    scope = json.loads(grant.resource_scope)
    path = scope["path"]
    expected = f"{scope['root']}:{path}" if session_file else path
    roots = ("files", "session") if session_file else ("computer", "workspace")
    if (target != expected or grant.resource_display != expected
            or args.get("root", roots[0]) not in roots or args.get("path") != path or args.keys() - {"root", "path"}):
        return None
    location = "Session-Dateien" if session_file else f"Computer: {details['computer']}"
    return [approval.title, location, *grant_descriptions(grants)]


def push_approval_summary(approval: ApprovalRequest) -> str | None:
    """Use the original requested grant; use the full card for other scope options or missing details."""
    payload = approval.payload
    if (
        approval.request_type != "agent_action" or approval.status != "pending" or approval.decision is not None
        or approval.resolved_at is not None or not approval.session_id or not approval.run_id
        or not isinstance(payload, dict) or payload.get("sensitiveAccess") is not False
        or "skillDraft" in payload or "sharedDraft" in payload or payload.get("shellAnalysisComplete") is False
        or approval.resource_type == "execution_administrator"
    ):
        return None

    items = payload.get("displayItems")
    arguments = payload.get("arguments")
    if not isinstance(items, list) or not isinstance(arguments, dict):
        return None
    args = {k: v for k, v in arguments.items() if k != "_reason" and v is not None and v != []
            and not (k == "elevated" and v is False)}
    compact = approval.resource_type in {"shell_command", "execution_directory", "root_path"}
    details = {}
    sections = [approval.title, approval.summary]
    covered = []
    target = payload.get("resourceDisplay")
    if target is not None:
        covered.append(target)
        sections.append(f"Ziel: {target}")
    has_grant = False
    for item in items:
        if not isinstance(item, dict):
            return None
        role, value = item.get("role"), item.get("value")
        if role == "grant":
            if has_grant or item.get("format") != "list" or not isinstance(value, list) or not value:
                return None
            has_grant = True
            continue
        if compact:
            if role not in ("command", "computer", "directory") or role in details or not _displayable(value):
                return None
            details[role] = value
            continue
        values = value if item.get("format") == "list" else [value]
        if (not _displayable(item.get("label")) or not isinstance(values, list) or not values
                or not all(_displayable(line) for line in values)):
            return None
        covered.extend(values)
        sections.append(f"{item['label']}: " + " · ".join(values))
    if has_grant != ("allow_session" in approval.available_decisions):
        return None
    if compact:
        sections = _compact_request(approval, details, args)
    else:
        # Never copy undisplayed parameters or redacted content to the device.
        if not covered or not all(_displayable(v) for v in covered) or any(v not in covered for v in args.values()):
            return None
        if has_grant:
            grants = validated_session_grants(approval)
            if not grants or any(g.access == "read_sensitive" for g in grants):
                return None
            sections.extend(grant_descriptions(grants))
    if not sections or len(sections) > 4 or not all(_displayable(line) for line in sections):
        return None
    text = "\n".join(sections)
    return text if len(text) <= 180 and not _PROTECTED_TEXT.search(text) else None

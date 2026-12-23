"""Project existing approval details into a complete, bounded iOS confirmation."""

import re
from unicodedata import category

from mato_loop_backend.models import ApprovalRequest
from mato_loop_backend.permissions.policy import session_grants_fingerprint

_PROTECTED_TEXT = re.compile(
    r"\[Redacted\]|(?:^|[^\w])(?:password|passwd|passphrase|secrets?|credentials?|tokens?|"
    r"access[_-]?key|api[_-]?key|private[_-]?key|\.env|\.ssh|\.gnupg|\.aws|\.azure|\.kube|\.netrc|\.npmrc|\.pypirc)(?!\w)",
    re.IGNORECASE,
)


def _displayable(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not any(
        category(char).startswith("C") and char not in "\n\t" for char in value
    )


def push_approval_summary(approval: ApprovalRequest) -> str | None:
    """Use the original requested grant; use the full card for other scope options or missing details."""
    payload = approval.payload
    if (
        approval.request_type != "agent_action" or approval.status != "pending" or approval.decision is not None
        or approval.resolved_at is not None or not approval.session_id or not approval.run_id
        or not isinstance(payload, dict) or payload.get("sensitiveAccess") is not False
        or "skillDraft" in payload or "sharedDraft" in payload
    ):
        return None

    title, summary = approval.title, approval.summary
    if not _displayable(title) or not _displayable(summary):
        return None
    sections = [title, summary]
    if payload.get("shellAnalysisComplete") is False:
        sections.append("Analyse unvollständig: Nicht alle Befehle und Pfade konnten geprüft werden.")
    covered = []
    target = payload.get("resourceDisplay")
    if target is not None:
        if not _displayable(target):
            return None
        covered.append(target)
        if target not in summary:
            sections.append(f"Ziel: {target}")

    items = payload.get("displayItems")
    if not isinstance(items, list):
        return None
    scopes_displayed = False
    for item in items:
        if not isinstance(item, dict) or not _displayable(item.get("label")):
            return None
        label, value = item["label"], item.get("value")
        values = value if item.get("format") == "list" else [value]
        if not isinstance(values, list) or not values or not all(_displayable(line) for line in values):
            return None
        covered.extend(values)
        sections.append(f"{label}:\n" + "\n".join(values))
        scopes_displayed |= label == "Freigegebener Bereich"
    if not covered:
        return None

    if "allow_session" in approval.available_decisions:
        scopes = payload.get("sessionGrants")
        if (
            not scopes_displayed or not isinstance(scopes, list) or not scopes
            or payload.get("sessionGrantsFingerprint") != session_grants_fingerprint(
                approval.capability, approval.resource_type, approval.resource_scope, scopes,
            )
        ):
            return None

    # Arguments are a completeness check, not a second source of display text.
    # Never copy undisplayed parameters, hidden credentials or redacted content to the device.
    args = payload.get("arguments")
    if not isinstance(args, dict):
        return None
    for key, value in args.items():
        if key == "_reason" or value is None or value == [] or (key == "elevated" and value is False):
            continue
        if key == "root" and value in ("files", "session", "computer", "workspace") and isinstance(args.get("path"), str):
            continue  # The resolved target already identifies the storage scope.
        if key == "elevated" and value is True and approval.resource_type == "execution_administrator":
            if "Administrator" in summary:
                continue
        if not _displayable(value) or (value not in covered and not (
            key == "path" and target == f"session:{value}"
        )):
            return None

    text = "\n\n".join(sections)
    return text if len(text.encode()) <= 1_200 and not _PROTECTED_TEXT.search(text) else None

"""Describe a native approval without deriving permissions from its preview."""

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
    return isinstance(value, str) and bool(value.strip()) and value.isprintable() and not _PROTECTED_TEXT.search(value)


def _preview(lines: list[str]) -> str:
    # Keep actions and routing inside the encrypted APNs envelope, even for long commands.
    text = "\n".join(lines)
    if len(text) <= 180 and len(lines) <= 4:
        return text
    return " · ".join(lines)[:155].rstrip() + "… (Vorschau gekürzt)"


def push_approval_summary(approval: ApprovalRequest) -> str:
    """Use host display fields only. Never copy arbitrary arguments or draft contents."""
    payload = approval.payload or {}
    if approval.request_type == "memory_change":
        return _preview([approval.title, approval.summary])
    if payload.get("sensitiveAccess") is not False:
        return "Vertraulicher Zugriff. Geschützte Details im Chat prüfen."
    title = approval.title if _displayable(approval.title) else "Freigabe erforderlich"
    if approval.resource_type == "execution_administrator":
        return _preview([title, "Administratorrechte · Details im Chat prüfen."])
    if payload.get("shellAnalysisComplete") is False:
        return _preview([title, "Befehlsanalyse unvollständig · Details im Chat prüfen."])
    target = payload.get("resourceDisplay")
    if approval.capability == "execution_agent.select" and _displayable(target):
        return _preview([title, f"Zielcomputer: {target}"])
    if approval.resource_type not in {"shell_command", "execution_directory", "root_path"}:
        summary = approval.summary if _displayable(approval.summary) else "Geschützte Details im Chat prüfen."
        return _preview([title, summary])

    grants = validated_session_grants(approval)
    fallback = _preview([title, "Vollständige Details im Chat prüfen."])
    if len(grants) != 1 or grants[0].access == "read_sensitive":
        return fallback
    grant = grants[0]
    items = payload.get("displayItems") or []
    fields = {item.get("role"): item.get("value") for item in items if isinstance(item, dict) and item.get("role")}
    computer = fields.get("computer")
    if approval.resource_type != "root_path" and not _displayable(computer):
        return fallback
    if approval.resource_type == "shell_command":
        scope = _shell_command_scope(approval.resource_scope)
        command, directory = fields.get("command"), fields.get("directory")
        if (scope and scope["analysisComplete"] and payload.get("shellAnalysisComplete") is True
                and grant.resource_type == "shell_action" and _displayable(command) and _displayable(directory)
                and directory == scope["currentDirectory"] and command == (payload.get("arguments") or {}).get("command")
                and grant.resource_scope == shell_action_scope(UUID(scope["agentId"]), directory, command)):
            return _preview([f"Computer: {computer}", *grant_descriptions(grants), "Nebenwirkungen möglich."])
        return fallback
    if not _displayable(target) or grant.resource_display != target:
        return fallback
    location = "Session-Dateien" if approval.resource_type == "root_path" else f"Computer: {computer}"
    return _preview([title, location, *grant_descriptions(grants)])

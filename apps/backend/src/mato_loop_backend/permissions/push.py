"""Conservative, presentation-only eligibility for encrypted approval pushes."""

import json
import re
from uuid import UUID

from mato_loop_backend.models import ApprovalRequest
from mato_loop_backend.permissions import policy

_READ_FIELDS = {
    "toolCallId", "tool", "arguments", "toolDisplay", "resourceDisplay", "displayItems",
    "policyIntegrationId", "policyResourceKey", "agentProfileId", "trustLevel", "sensitiveAccess",
    "sessionGrants", "grantOptions", "runActionScope", "runActionOnly", "sessionGrantsFingerprint",
}
_READ_ARGUMENTS = {
    "root", "path", "_reason", "offset", "limit", "elevated", "session_id", "sudo_password_ref", "pdf_pages",
}
_TEXT_PATH = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_-]*/)*[A-Za-z0-9][A-Za-z0-9_-]*\.(?:md|txt|rst)")
_SENSITIVE_NAME = re.compile(
    r"passw|passwd|passphrase|secret|credential|token|key|private|vertraulich|geheim|zugang|auth|cookie|vault",
    re.IGNORECASE,
)


def push_approval_summary(approval: ApprovalRequest) -> str | None:
    """Describe only the default run grant; never offer a grant option or session consent."""
    payload = approval.payload
    if (
        approval.request_type != "agent_action"
        or approval.status != "pending"
        or approval.decision is not None
        or approval.resolved_at is not None
        or not isinstance(approval.session_id, UUID)
        or not isinstance(approval.run_id, UUID)
        or approval.action_kind != "read"
        # Both ordinary file producers use medium, including for a single verified file.
        or approval.risk_level != "medium"
        or approval.available_decisions != ["allow_once", "allow_session", "deny"]
        or not isinstance(payload, dict)
        or payload.keys() != _READ_FIELDS
        or payload["tool"] != "read"
        or payload["trustLevel"] != "private"
        or payload["sensitiveAccess"] is not False
        or payload["runActionOnly"] is not False
        or not isinstance(payload["runActionScope"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", payload["runActionScope"])
        or payload["policyIntegrationId"] is not None
        or payload["policyResourceKey"] is not None
        or not isinstance(approval.resource_scope, str)
        or len(approval.resource_scope) > 256
    ):
        return None

    try:
        profile = payload["agentProfileId"]
        if profile is not None and (not isinstance(profile, str) or str(UUID(profile)) != profile):
            return None
        scope = json.loads(approval.resource_scope)
    except ValueError:
        return None
    if not isinstance(scope, dict) or not isinstance(path := scope.get("path"), str):
        return None
    args = payload["arguments"]
    if (
        not isinstance(args, dict)
        or args.keys() - _READ_ARGUMENTS
        or args.get("path") != path
        or type(offset := args.get("offset", 1)) is not int or offset < 1
        or type(limit := args.get("limit", 1000)) is not int or not 1 <= limit <= 1000
        or args.get("elevated", False) is not False
        or args.get("sudo_password_ref") is not None
        or args.get("session_id") is not None
        or args.get("pdf_pages", []) != []
        or not _TEXT_PATH.fullmatch(path.removeprefix("/"))
        or _SENSITIVE_NAME.search(path)
        or policy.confidential_execution_path(path)
    ):
        return None

    items = []
    if (approval.capability, approval.resource_type) == ("session.files.read", "root_path"):
        expected = {"identity": str(approval.session_id), "path": path, "root": "session"}
        if (
            args.get("root") not in ("files", "session")
            or path.startswith("/")
            or approval.resource_scope != json.dumps(expected, separators=(",", ":"), sort_keys=True)
        ):
            return None
        display, grant_type = f"session:{path}", "session_path"
        location = f"im Chat {approval.session_id}"
    elif (approval.capability, approval.resource_type) == ("filesystem.read", "execution_directory"):
        agent_id = scope.get("agentId")
        if args.get("root") not in ("computer", "workspace") or not isinstance(agent_id, str):
            return None
        try:
            if approval.resource_scope != policy.execution_directory_scope(UUID(agent_id), path):
                return None
        except ValueError:
            return None
        fields = payload["displayItems"]
        if not isinstance(fields, list) or not fields or not isinstance(fields[0], dict):
            return None
        name = fields[0].get("value")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,35}", name)
            or _SENSITIVE_NAME.search(name)
        ):
            return None
        items.append({"label": "Computer", "value": name, "format": "text"})
        display, grant_type = path, "execution_path"
        location = f"auf {name} ({agent_id})"
    else:
        return None

    # Directories and unknown targets get recursive grants even for a nonrecursive
    # list. Reconstruct only an exact file grant, never a parent or subtree.
    request = policy.PermissionRequest(
        capability=approval.capability, resource_type=approval.resource_type,
        resource_scope=approval.resource_scope, action_kind="read", risk_level="medium",
        title="", summary="", resource_display=display,
        session_grants=(policy.SessionGrantScope("read", grant_type, approval.resource_scope, display),),
    )
    items.append({
        "label": "Freigegebener Bereich", "format": "list", "value": policy.session_grants_display(request),
    })
    grants = policy.session_grants_payload(request)
    if (
        payload["resourceDisplay"] != display
        or payload["displayItems"] != items
        or payload["sessionGrants"] != grants
        or payload["sessionGrantsFingerprint"] != policy.session_grants_fingerprint(
            request.capability, request.resource_type, request.resource_scope, grants,
        )
        or payload["grantOptions"] != policy.session_grant_options_payload(request)
    ):
        return None

    summary = f"Nur für diesen Lauf: Datei „{path}“ {location} lesen"
    return summary if len(summary) <= 120 else None

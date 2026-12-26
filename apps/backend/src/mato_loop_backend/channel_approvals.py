"""Lossless host approval presentations for personal channels, never grants."""

import hashlib
import json
import re
from uuid import UUID, uuid5

from mato_loop_backend.models import ApprovalRequest
from mato_loop_backend.privacy.pseudonymization import contains_secret

MAX_APPROVAL_PROMPT_TEXT = 3_500
MANAGEMENT = {"session.handoff": "session_handoff", "project.create": "project_create"}
_SPOKEN_TEXT = re.compile(r"[\w .,!?:()–-]+")
_PROTECTED = re.compile(
    r"\b(?:passwor[dt]|passphrase|zugangsdaten|credentials?|api[ _-]?(?:key|schlüssel)|"
    r"(?:access|refresh|auth)[ _-]?token|(?:run|session)-secret|geheimnis|secret|token)\b|\[\[MLP_", re.I,
)


def approval_revision(request: ApprovalRequest) -> str:
    """Bind the immutable request, including display values not covered by runActionScope."""
    return hashlib.sha256(json.dumps([
        request.id, request.user_id, request.session_id, request.run_id, request.request_type,
        request.capability, request.action_kind, request.resource_type, request.resource_scope,
        request.risk_level, request.title, request.summary, request.reason, request.available_decisions, request.payload,
    ], sort_keys=True, default=str).encode()).hexdigest()


def _management_details(request: ApprovalRequest, *, voice: bool) -> list[str] | None:
    # Only use the complete, scope-bound fields produced by the host tool.
    from mato_loop_backend.agent.run_support import _run_action_scope
    from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
    from mato_loop_backend.providers.base import ToolCall

    data = request.payload
    tool = MANAGEMENT.get(request.capability)
    target = data.get("resourceDisplay")
    args = data.get("arguments")
    call_id = data.get("toolCallId")
    if (
        not tool or (request.resource_type, request.action_kind, data.get("tool")) != (tool, tool, tool)
        or request.available_decisions != ["allow_once", "deny"] or data.get("runActionOnly") is not True
        or data.get("subagentSessionId") or data.get("grantOptions") or request.risk_level != "medium"
        or not all(isinstance(value, UUID) for value in (request.id, request.run_id, request.session_id, request.user_id))
        or not isinstance(call_id, str) or not call_id or not isinstance(args, dict) or not target
    ):
        return None
    flags = {key: data[key] for key in ("privateRelease", "destinationApproval") if key in data}
    if tool == "session_handoff" and (
        flags.get("privateRelease") is not False or not isinstance(flags.get("destinationApproval"), bool)
    ):
        return None
    if tool == "project_create" and flags:
        return None
    items = data.get("displayItems")
    if not isinstance(items, list) or not items or len(items) > 12:
        return None
    permission = PermissionRequest(
        capability=request.capability, resource_type=tool, resource_scope=request.resource_scope,
        action_kind=tool, title=request.title, summary=request.summary, risk_level=request.risk_level,
        approval_details=flags or None, resource_display=target,
        display_items=tuple(PermissionDisplayItem(**item) for item in items),
    )
    if data["runActionScope"] != _run_action_scope(permission, ToolCall(call_id, tool, args)):
        return None
    expected = [(item.label, item.value) for item in permission.display_items]
    if tool == "project_create":
        if request.resource_scope != str(uuid5(request.run_id, f"project-create:{call_id}:{target}")):
            return None
    else:
        destination, operation, revision = request.resource_scope.split(":")
        if (operation != str(uuid5(request.run_id, f"session-handoff:{call_id}"))
                or not re.fullmatch("[0-9a-f]{64}", revision)):
            return None
        if not args.get("session_id") and destination != "standalone":
            expected.insert(1, ("Projekt-ID", str(UUID(destination))))
    details = []
    for label, value in expected:
        if label == "Rechte im Ziel":
            value = ". ".join(value)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            return None
        if voice:
            if not _SPOKEN_TEXT.fullmatch(value.removeprefix("/chat?session=") if label in {
                "Ziellink", "Öffentliche Session", "Ursprungs-Session"
            } else value):
                return None
        else:
            details.append(f"{label}: {value}")
    if not voice:
        return details
    if tool == "project_create":
        return [f"Soll ich das leere Projekt „{target}“ anlegen?"]
    fields = dict(expected)
    project = fields["Projekt"]
    where = "ohne Projekt" if project == "Ohne Projekt" else f"im Projekt „{project}“"
    kind = "neue Session" if "Neue Session" in fields else "öffentliche Session" if "Öffentliche Session" in fields else "Session"
    destination = f"die {kind} „{target}“ {where}"
    if args["mode"] == "create" and "Übergabetext" not in fields:
        return [f"Soll ich {destination} anlegen?"]
    lines = [f"Es geht um {destination}."]
    if rights := fields.get("Rechte im Ziel"):
        lines.append("Dort gelten andere Rechte. " + ". ".join(rights) + ".")
    if model := fields.get("Zielmodell (öffentlich)"):
        lines.append(f"Der Auftrag geht an das öffentliche Modell {model}.")
    elif model := fields.get("Zielmodell"):
        lines.append(f"Dort arbeitet {model}.")
    action = {"note": "das dort nur als Notiz ablegen", "start": "den Auftrag dort starten",
              "implement": "dort mit der Umsetzung beginnen"}[args["mode"]]
    return [*lines, f"Der Text lautet: „{fields['Übergabetext']}“", f"Soll ich {action}?"]


def _ordinary_details(request: ApprovalRequest, *, voice: bool, session_title: str | None = None) -> list[str] | None:
    data = request.payload
    items = data.get("displayItems", [])
    if not isinstance(items, list) or len(items) > 12:
        return None
    details = []
    target = data.get("resourceDisplay")
    if target and not (voice and target in request.summary):
        details.append(f"Es geht um „{target}“." if voice else f"Ziel: {target}")
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str) or not item["label"].strip():
            return None
        value = item.get("value")
        if isinstance(value, list) and value and all(isinstance(v, str) and v.strip() for v in value):
            value = "; ".join(value)
        if not isinstance(value, str) or not value.strip():
            return None
        # A spoken yes never grants reusable session access.
        if voice and item['label'] == 'Freigegebener Bereich' and 'allow_session' in request.available_decisions:
            continue
        details.append(f"{item['label']} „{value}“." if voice else f"{item['label']}: {value}")
    if request.resource_type == "shell_command" or request.capability.startswith("shell.") or data.get("tool") == "shell_run":
        # A spoken command cannot reliably convey flags, quotes or shell syntax.
        if (voice or request.action_kind != "shell_run" or request.resource_type != "shell_command"
                or data.get("shellAnalysisComplete") is not True or not data.get("shellCategories")
                or request.capability not in {f"shell.{category}" for category in data["shellCategories"]}
                or not any(i["label"] == "Shell-Befehl" and i["value"] == data.get("arguments", {}).get("command")
                           for i in items)):
            return None
    if request.action_kind == 'memory_write' and request.capability == 'memory.write':
        args = data['arguments']
        if args.get('action') == 'create':
            content = args.get('content')
            if not isinstance(content, str) or not content.strip():
                return None
            if voice:
                pin = ' und immer berücksichtigen' if args.get('pin') else ''
                origin = [f'In der Session „{session_title}“:'] if session_title else []
                return [*origin, f'„{content}“ Soll ich mir das für künftige Gespräche merken{pin}?']
            details.append(f'Inhalt: „{content}“')
    if not voice:
        return details
    where = f' in der Session „{session_title}“' if session_title else ''
    intro = f'Ich benötige{where} einmalig'
    if request.reason and request.reason != 'Keine Begründung angegeben':
        details.insert(0, request.reason)
    if not request.summary.startswith('Der Agent möchte '):
        return [f'{intro} deine Freigabe.', *details, request.summary, 'Gibst du das frei?']
    action = request.summary.removeprefix('Der Agent möchte ').removesuffix('.')
    if request.action_kind == 'select_execution_agent' and target and action == f'für diese Session den Computer {target} übernehmen':
        return [f'{intro} Zugriff auf den Computer „{target}“.', *details,
                'Gibst du die Übernahme für diese Session frei?']
    if action.startswith('auf ') and action.endswith(' zugreifen') or target and action == f'{target} verwenden':
        access = f'auf „{target}“' if action.endswith(' verwenden') else action.removesuffix(' zugreifen')
        operation = request.title.removesuffix(' erlauben?').removesuffix('?')
        return [f'{intro} Zugriff {access}.', f'Aktion: {operation}.', *details, 'Gibst du das frei?']
    origin = [f'{intro} deine Freigabe.'] if session_title else []
    return [*origin, *details, f'Darf ich {action}?']


def approval_presentation(request: ApprovalRequest, *, voice: bool = False, session_title: str | None = None) -> str | None:
    """Fail closed instead of eliding protected content or shortening a decision."""
    data = request.payload
    if (
        request.request_type != "agent_action" or request.status != "pending" or request.resolved_at or request.decision
        or not isinstance(data, dict) or data.get("sensitiveAccess") is not False
        or not isinstance(data.get("runActionScope"), str) or not re.fullmatch(r"[a-f0-9]{64}", data["runActionScope"])
        or not isinstance(request.available_decisions, list)
        or "allow_once" not in request.available_decisions or "deny" not in request.available_decisions
        or not request.capability or not request.resource_type or not request.action_kind or not request.resource_scope
        or request.action_kind in {"terminal_command", "build_skill", "edit_skill"}
        or request.resource_type in {"execution_administrator", "secret", "personal_variable_collection"}
        or request.capability in {"secrets.access", "secrets.write", "secrets.forward", "integration.private_data.release", "session.read_sensitive"}
        or data.get("privateRelease") or data.get("tool") == "secret_input"
        or {"sharedDraft", "draftFile", "skillDraft", "administratorAgentId", "argumentEdit", "automationPreview",
            "automationChange", "settingsTargetHash", "browser", "openscad"}.intersection(data)
        or not request.title or not request.title.strip() or len(request.title) > 200
        or not request.summary or not request.summary.strip() or len(request.summary) > 1000
        or len(request.reason or "") > 500 or not isinstance(data.get("resourceDisplay") or "", str)
        or len(data.get("resourceDisplay") or "") > 500
    ):
        return None
    grants = data.get("sessionGrants", [])
    args = data.get("arguments", {})
    if (
        not isinstance(grants, list) or any(not isinstance(g, dict) or g.get("category") == "read_sensitive" for g in grants)
        or not isinstance(args, dict) or args.get("elevated") or args.get("sudo_password_ref") or args.get("environment")
        or any(value is not None and key.startswith("protected_") for key, value in args.items())
        or not isinstance(data.get("shellCategories", []), list)
        or any(category not in ("read", "write", "delete") for category in data.get("shellCategories", []))
    ):
        return None
    management = (request.capability in MANAGEMENT or request.action_kind in MANAGEMENT.values()
                  or request.resource_type in MANAGEMENT.values() or data.get("tool") in MANAGEMENT.values())
    try:
        details = (_management_details(request, voice=voice) if management else
                   _ordinary_details(request, voice=voice, session_title=session_title))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if details is None:
        return None
    reason = request.reason if request.reason != "Keine Begründung angegeben" else None
    if voice:
        lines = details
        if management and session_title:
            lines = [f'In der Session „{session_title}“:', *lines]
        # Omitting UI-only material must never turn a protected request into a speakable one.
        omitted = ' '.join((request.title, request.summary, reason or '', data.get('resourceDisplay') or ''))
        if _PROTECTED.search(omitted) or contains_secret(omitted):
            return None
    else:
        lines = [request.title, *([f"Grund: {reason}"] if reason else []), *details, request.summary]
    if not all(line.isprintable() for line in lines):
        return None
    text = " ".join(lines) if voice else "Freigabe erforderlich\n" + "\n".join(lines)
    if len(text.encode("utf-16-le")) > 2 * (800 if voice else MAX_APPROVAL_PROMPT_TEXT):
        return None
    return None if _PROTECTED.search(text) or contains_secret(text) else text

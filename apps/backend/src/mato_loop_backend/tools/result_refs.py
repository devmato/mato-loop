"""Protect tool output before it becomes history. Only the host mints usable references."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import unquote_plus, urlsplit
from uuid import UUID, uuid4

from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionDisplayItem,
    PermissionRequest,
)
from mato_loop_backend.settings import IntegrationSettings
from mato_loop_backend.tools.actions import _RESULT_FORWARD
from mato_loop_backend.tools.context import ResultSource, ToolContext
from mato_loop_backend.tools.contracts import ToolResult

# Exact names, not a suffix test: eventToken, snapshotToken and pagination cursors
# have independent contracts. A field declared by the tool can only add protection.
_CREDENTIALS = frozenset({
    "accesstoken", "refreshtoken", "idtoken", "authtoken", "bearertoken", "token",
    "apikey", "password", "passwd", "clientsecret", "secret", "privatekey", "authorization",
    "cookie", "setcookie", "sessiontoken", "downloadticket", "ticket", "signedurl", "presignedurl",
})
_SIGNATURES = _CREDENTIALS | {"sig", "signature", "xamzsignature", "xgoogsignature", "xamzsecuritytoken"}
_URL = re.compile(r'''https?://[^\s<>"'\\]+''', re.I)
_BEARER = re.compile(r"\bBearer[ \t]+([a-z0-9._~+/-]+=*)", re.I)


def _key(name: str) -> str:
    return name.lower().replace("-", "").replace("_", "")


def signature_values(url: str) -> set[str]:
    """Mask a ticket even if a process or integration echoes just the query value."""
    values = set()
    for pair in url.partition("?")[2].split("&"):
        name, _, value = pair.partition("=")
        if value and _key(unquote_plus(name)) in _SIGNATURES:
            values.update((value, unquote_plus(value)))
    return values


def _source(context: ToolContext) -> ResultSource:
    return ResultSource(context.bound_options.get("integration_id"), context.bound_options.get("binding_revision"))


def _transfer_request(context: ToolContext, key: UUID, field: str, settings: IntegrationSettings) -> PermissionRequest | None:
    from mato_loop_backend.tools.registry import _model_revision

    source = context.result_sources[key]
    target = _source(context)
    current = {str(item.id): item for item in settings.instances if item.enabled}
    for binding in (source, target):
        instance = current.get(binding.integration_id)
        if (instance is None or instance.owner_id not in (None, context.session.user_id)
                or _model_revision(instance) != binding.binding_revision):
            return None
    # Scope is opaque: neither credentials, connection configuration nor a live reference go into grants.
    scope = hashlib.sha256(json.dumps([
        str(key), source.integration_id, source.binding_revision, target.integration_id,
        target.binding_revision, context.tool_call.name, field,
    ], separators=(",", ":")).encode()).hexdigest()
    sender = current[source.integration_id].name
    receiver = current[target.integration_id].name
    return PermissionRequest(
        capability=_RESULT_FORWARD.capability, resource_type="result_transfer", resource_scope=scope,
        action_kind="forward_tool_result", risk_level="high", title="Geschütztes Tool-Ergebnis weitergeben?",
        summary="Die Zielintegration erhält den echten Wert. Die Freigabe gilt nur für diesen Wert und das angegebene Zielfeld.",
        resource_display=f"{sender} → {receiver} · {context.tool_call.name}.{field}",
        display_items=(
            PermissionDisplayItem("Quelle", f"{sender} ({source.integration_id})"),
            PermissionDisplayItem("Ziel", f"{receiver} ({target.integration_id})"),
            PermissionDisplayItem("Zielfeld", f"{context.tool_call.name}.{field}"),
        ),
    )


async def integration_result_value(context: ToolContext, key: UUID, field: str) -> str | ToolResult:
    source = context.result_sources.get(key)
    target = _source(context)
    if (not source or not source.integration_id or not source.binding_revision or not target.integration_id
            or not target.binding_revision or key not in context.one_time_secrets):
        return ToolResult.error("secret.valueRefUnavailable")
    if source == target:
        return context.one_time_secrets[key]
    if source.integration_id == target.integration_id:
        return ToolResult.error("approval.targetChanged")
    request = _transfer_request(context, key, field, await context.current_integrations())
    if request is None:
        return ToolResult.error("approval.targetChanged")
    if await context.ask(request) != PermissionDecision.ALLOW:
        return ToolResult.error("permission.denied")
    context.result_transfers[key, field] = request
    return context.one_time_secrets[key]


async def recheck_transfers(context: ToolContext, settings: IntegrationSettings | None = None) -> ToolResult | None:
    """Revalidate just before dispatch, including after any later credential prompts."""
    if not (transfers := getattr(context, "result_transfers", None)):
        return None
    settings = settings or await context.current_integrations()
    for (key, field), request in transfers.items():
        if (key not in context.result_sources or key not in context.one_time_secrets
                or _transfer_request(context, key, field, settings) != request):
            return ToolResult.error("approval.targetChanged")
        if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
            return ToolResult.error("permission.denied")
    for key, _ in transfers:
        context.result_sources[key].recipients.add(context.bound_options["integration_id"])
    return None


def resolve_download_url(context: ToolContext, reference: str) -> str | ToolResult:
    try:
        key = UUID(reference.removeprefix("run-secret:"))
        if reference == f"run-secret:{key}" and key in context.result_sources:
            value = context.one_time_secrets.get(key)
            if value and not any(c.isspace() or ord(c) < 32 for c in value):
                url = urlsplit(value)
                if url.scheme == "https" and url.hostname and url.username is None and not url.fragment:
                    return value
    except ValueError:
        pass
    return ToolResult.error("secret.valueRefUnavailable")


def protect_result(result: ToolResult, context: ToolContext, fields: tuple[str, ...] = ()) -> ToolResult:
    """Handle JSON and embedded JSON text, including duplicate MCP representations."""
    declared = {_key(name) for name in (*result.protected_fields, *fields)}
    source = _source(context)
    replacements = {}
    forwarded = set()
    for key, origin in context.result_sources.items():
        text = context.one_time_secrets.get(key)
        if text and (origin == source or source.integration_id in origin.recipients):
            replacements[text] = f"run-secret:{key}"
            if source.integration_id in origin.recipients:
                forwarded.add(text)
    initial_count = len(replacements)

    def capture(text: str) -> str:
        if not text:
            return text
        if text in replacements:
            return replacements[text]
        if (len(text) > 16_384 or "\0" in text or len(context.result_sources) >= 256
                or len(replacements) - initial_count >= 64):
            raise ValueError("Protected result exceeds limits")
        if result.is_error:
            replacements[text] = "[redacted]"
        else:
            key = uuid4()
            context.one_time_secrets[key] = text
            context.result_sources[key] = _source(context)
            replacements[text] = f"run-secret:{key}"
        return replacements[text]

    def embedded(value: str, depth: int, transform) -> str | None:
        if not value.lstrip().startswith(("{", "[")):
            return None
        if depth >= 3:
            raise ValueError("Too many embedded JSON documents")
        try:
            nested = json.loads(value)
        except ValueError:
            return None
        safe = transform(nested, depth + 1)
        return value if nested == safe else json.dumps(safe, ensure_ascii=False)

    def visit(value, depth=0):
        if isinstance(value, dict):
            safe = {}
            for name, item in value.items():
                key = _key(name)
                if key in declared or (key in _CREDENTIALS and isinstance(item, str)):
                    safe[name] = capture(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
                else:
                    safe[name] = visit(item, depth)
            return safe
        if isinstance(value, list):
            return [visit(item, depth) for item in value]
        if not isinstance(value, str):
            return value
        if (safe := embedded(value, depth, visit)) is not None:
            return safe
        text = _URL.sub(lambda m: capture(m[0]) if signature_values(m[0]) else m[0], value)
        return _BEARER.sub(lambda m: "Bearer " + capture(m[1]), text)

    def mask_echoes(value, depth=0):
        if isinstance(value, dict):
            return {mask_echoes(name, depth): mask_echoes(item, depth) for name, item in value.items()}
        if isinstance(value, list):
            return [mask_echoes(item, depth) for item in value]
        if not isinstance(value, str):
            return value
        if value in replacements or value in markers:
            return replacements.get(value, value)
        # Match echoes before JSON escaping, even when the credential was discovered later.
        if (safe := embedded(value, depth, mask_echoes)) is not None:
            return safe
        for text in echoes:
            value = value.replace(text, "[redacted]")
        return value

    try:
        try:
            payload = json.loads(result.content)
            structured = True
        except ValueError:
            payload = result.content
            structured = False
        safe = visit(payload)
        if replacements:
            # Also catch duplicate free text and values echoed by a subsequent call.
            markers = set(replacements.values())
            parts = {piece for text in replacements if _URL.fullmatch(text) for piece in signature_values(text)}
            echoes = sorted((text for text in parts | replacements.keys() if len(text) >= 4 or text in forwarded),
                            key=len, reverse=True)
            safe = mask_echoes(safe)
            result.metadata = mask_echoes(result.metadata)
        if safe != payload:
            result.content = json.dumps(safe, ensure_ascii=False) if structured else safe
    except (ValueError, RecursionError):
        return ToolResult.error("integration.invalidResponse")
    return result

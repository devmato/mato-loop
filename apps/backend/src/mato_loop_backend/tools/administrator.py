from __future__ import annotations

import json
from dataclasses import replace

from mato_loop_backend.execution import ExecutionClientError
from mato_loop_backend.execution.client import ExecutionResult
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionDisplayItem,
    PermissionRequest,
)
from mato_loop_backend.tools import access
from mato_loop_backend.tools.arguments import SecretInputArguments, SecretInputField
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolResult
from mato_loop_backend.tools.interaction import collect_secret_input
from mato_loop_backend.tools.secrets import (
    discard_sudo_reference,
    effective_sudo_reference,
    resolve_sudo_password,
)


class AdministratorAuthenticationResult(ExecutionResult):
    passwordless: bool


async def authorize(context: ToolContext, request: PermissionRequest, reference=None) -> bool:
    if context.user_denied:
        return False
    decision = await context.ask_handler(request, check_only=True)
    if decision in {PermissionDecision.DENY, PermissionDecision.USER_DENIED}:
        return False
    reference = await effective_sudo_reference(context.db, context.session, context.run_secret_refs, context.execution_client.agent_id, reference)
    if reference is None:
        await context.db.commit()
        authentication = await context.execution_client.request(
            "administrator.run", {"operation": "authenticate", "arguments": {}}, AdministratorAuthenticationResult,
        )
        if not authentication.passwordless:
            name = f"SUDO_PASSWORD_{context.execution_client.agent_id.hex.upper()}"
            result = await collect_secret_input(SecretInputArguments(inputs=[SecretInputField(
                name=name, label="Administrator-Passwort",
                question="Welches sudo-Passwort soll für diesen Computer verwendet werden?",
                administrator=True,
            )]), context)
            if result.is_error:
                context.user_denied = result.metadata["errorCode"] == "question.rejected"
                raise ExecutionClientError(result.metadata["errorCode"])
            if name in json.loads(result.content)["unanswered"]:
                context.user_denied = True
                raise ExecutionClientError("question.rejected")
    previews = []
    fields = (
        (("oldString", "Vorher"), ("newString", "Nachher")) if context.tool_call.name == "edit_file"
        else (("content", "Dateiinhalt"),) if context.tool_call.name == "write_file" else ()
    )
    for field, label in fields:
        value = (
            None if context.tool_call.arguments.get(f"protected_{field}") is not None
            else context.tool_call.arguments.get(field)
        )
        preview = value[:8000] + ("\n[Vorschau gekürzt]" if len(value) > 8000 else "") if isinstance(value, str) else "Geschützter Text"
        previews.append(PermissionDisplayItem(label, preview, "code"))
    if context.tool_call.name == "delete_path":
        previews.append(PermissionDisplayItem(
            "Rekursiv löschen", "Ja" if context.tool_call.arguments.get("recursive", False) else "Nein",
        ))
    return await access.allow(context, replace(
        request, action_kind=context.tool_call.name,
        display_items=(*request.display_items, *previews),
    ))


async def request_arguments(context: ToolContext, operation: str, arguments: dict, reference=None) -> dict | ToolResult:
    client = context.execution_client
    password = await resolve_sudo_password(context, reference, client.agent_id)
    if isinstance(password, ToolResult):
        return password
    return {"operation": operation, "arguments": arguments, **({"sudoPassword": password} if password else {})}


async def invoke(context: ToolContext, operation: str, arguments: dict, result_type, reference=None):
    payload = await request_arguments(context, operation, arguments, reference)
    if isinstance(payload, ToolResult):
        return payload
    try:
        await context.db.commit()
        return await context.execution_client.request("administrator.run", payload, result_type)
    except ExecutionClientError as exc:
        if exc.code in {"process.sudoAuthFailed", "process.sudoAuthRequired"}:
            reference = await effective_sudo_reference(context.db, context.session, context.run_secret_refs, context.execution_client.agent_id, reference)
            discard_sudo_reference(context, reference)
        raise

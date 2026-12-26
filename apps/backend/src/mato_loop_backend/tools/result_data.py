"""Shared, authorized readback of stored tool results."""
from __future__ import annotations

import asyncio
import json
import re
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import defer, selectinload

import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.agent.projection import (
    _PROTECTED_RESULTS,
    _history_tool_result,
    _ToolHistory,
)
from mato_loop_backend.agent.skill_context import guarded_skill_result
from mato_loop_backend.models import Message
from mato_loop_backend.permissions.policy import PermissionRequest
from mato_loop_backend.privacy.pseudonymization import contains_secret
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.actions import _SESSION_TOOL_RESULT_READ
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolResult

# A session grant does not cover other snapshots, private context or protected inputs.
SEPARATELY_PROTECTED_RESULTS = _PROTECTED_RESULTS | {
    "session_state", "message_metadata", "session_browse", "session_search", "shell_job", "task", "task_stop",
    "load_skill", "read_skill_file", "edit_skill", "save_skill", "build_skill",
    "variable_read", "variable_write", "customize_matoloop", "update_user_profile", "update_agent_identity",
}


async def load_tool_result(
    context: ToolContext, message_id: UUID, *, for_data: bool = False,
) -> tuple[Message, _ToolHistory, list[Message]] | ToolResult:
    if not await tools_access.allow(context, PermissionRequest(
        capability=_SESSION_TOOL_RESULT_READ.capability,
        resource_type="session_tool_result",
        resource_scope=str(message_id),
        action_kind="session_tool_result_read",
        risk_level="low",
        title="Tool-Ergebnis nachlesen?",
        summary="Der Agent möchte ein gespeichertes Tool-Ergebnis aus dieser Session nachlesen.",
        available_decisions=("allow_once", "deny"),
    )):
        return ToolResult.error("permission.denied")
    filters = [
        Message.id == message_id,
        Message.session_id == context.session.id,
        Message.role == "tool",
        Message.error_code.is_(None),
    ]
    if for_data:
        filters.append(Message.provider_data["_matoloop"]["runId"].astext == str(context.run_id))
    message = await context.db.scalar(
        select(Message).options(selectinload(Message.attachments)).where(*filters)
    )
    if message is None:
        return ToolResult.error("session.messageNotFound")

    guarded = guarded_skill_result(message)
    host = (message.provider_data or {}).get("_matoloop", {})
    if for_data and (
        host.get("runId") != str(context.run_id) or host.get("errorCode") or host.get("partial")
        or guarded or not host.get("toolName") or host["toolName"] in SEPARATELY_PROTECTED_RESULTS
        or host["toolName"] == "call_tool"
        or message.trust_level not in {TrustLevel.PUBLIC.value, context.model_trust_level.value}
        or any((item.metadata_json or {}).get("protectedInput") for item in message.attachments)
    ):
        return ToolResult.error("session.messageNotFound")
    query = select(Message).where(Message.session_id == context.session.id).options(defer(Message.content, raiseload=True))
    if not guarded and message.created_at is not None:
        query = query.where(tuple_(Message.created_at, Message.id) <= tuple_(message.created_at, message.id))
        if host.get("runId") and host.get("toolName") and host["toolName"] not in {"session_read", "session_tool_result_read"}:
            query = query.where(Message.provider_data["_matoloop"]["runId"].astext == host["runId"])
    records = list((await context.db.scalars(query.order_by(Message.created_at, Message.id))).all())
    history = _ToolHistory(records)
    tool_name = history.names.get(message.id)
    if tool_name is None or (for_data and tool_name != host["toolName"]):
        return ToolResult.error("session.messageNotFound")
    return message, history, records


def _select_result_data(content: str, path: str) -> str:
    if not path:
        return content
    if not path.startswith("/") or re.search(r"~(?![01])", path):
        raise ValueError("Invalid JSON Pointer")
    value = json.loads(content)
    for token in path[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            value = value[int(key)]
        else:
            raise ValueError("Invalid JSON Pointer target")
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, allow_nan=False)


async def resolve_result_data(context: ToolContext, message_id: UUID, path: str = "") -> str | ToolResult:
    """Copy ordinary result text using the same safe projection as result readback, without paging."""
    settings = context.tool_settings
    ceiling = settings._delegation_ceiling
    if (
        settings._agent_profile_unavailable or not settings.tool_availability.get("session_tool_result_read", True)
        or (ceiling is not None and "session_tool_result_read" not in ceiling["toolNames"])
    ):
        return ToolResult.error("permission.denied")
    loaded = await load_tool_result(context, message_id, for_data=True)
    if isinstance(loaded, ToolResult):
        return loaded
    message, history, _ = loaded
    try:
        content = _history_tool_result(message, history.names[message.id], history=history)
        # Check the whole source before selection: a pointer could discard a credential's label.
        if (
            re.search(r'(?:run|session)-secret:|"(?:valueRef|value_ref)"\s*:', content)
            or await asyncio.to_thread(contains_secret, content)
        ):
            return ToolResult.error("session.messageNotFound")
        selected = _select_result_data(content, path)
        selected.encode("utf-8")
        return selected
    except (ValueError, LookupError, RecursionError):
        return ToolResult.error("tool.invalidArguments", field="data_path", params={
            "reason": "invalid_value", "hint": "Use a JSON Pointer to an existing value or omit data_path for the whole result.",
        })

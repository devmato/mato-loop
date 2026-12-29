from __future__ import annotations

import json
import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import Message

_REFERENCE = re.compile(
    r"^(event|task|mail|attachment|file|page):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):(\d{1,3})$"
)
_SOURCES = {
    "calendar_query_events": ("event", "events", "eventToken", True),
    "calendar_create_event": ("event", "event", "eventToken", False),
    "calendar_update_event": ("event", "event", "eventToken", False),
    "tasks_query": ("task", "tasks", "taskToken", True),
    "tasks_create": ("task", "task", "taskToken", False),
    "tasks_create_many": ("task", "created", "taskToken", True),
    "tasks_update": ("task", "task", "taskToken", False),
    "tasks_set_completed": ("task", "task", "taskToken", False),
    "knowledge_search": ("page", "results", "pageToken", True),
    "knowledge_read_book": ("page", "pages", "pageToken", True),
    "knowledge_read_page": ("page", "page", "pageToken", False),
    "knowledge_create_page": ("page", "page", "pageToken", False),
    "mail_search": ("mail", "messages", "messageToken", True),
    "mail_create_draft": ("mail", None, "messageToken", False),
    "mail_attach_files": ("mail", None, "messageToken", False),
    "mail_update_draft": ("mail", None, "messageToken", False),
    "m365_search": ("mail", "messages", "messageToken", True),
    "m365_reply": ("mail", "draft", "messageToken", False),
    "m365_draft": ("mail", "draft", "messageToken", False),
    "m365_calendar": ("event", "events", "eventToken", True),
    "m365_get_event": ("event", "event", "eventToken", False),
    "m365_create_event": ("event", "event", "eventToken", False),
    "m365_update_event": ("event", "event", "eventToken", False),
    "m365_todo_create": ("task", "resource", "resourceToken", False),
    "m365_todo_update": ("task", "resource", "resourceToken", False),
    "m365_todo_attach": ("task", "attachment", "resourceToken", False),
    "m365_file_save": ("file", None, "itemToken", False),
}
_VARIANT_SOURCES = {
    "mail_get_message": (
        ("mail", "message", "messageToken", False),
        ("attachment", "message.attachments", "attachmentToken", True),
    ),
    "m365_todo": (
        ("task", "resources", "resourceToken", True),
        ("task", "resource", "resourceToken", False),
    ),
    "m365_get_message": (
        ("mail", "message", "messageToken", False),
        ("mail", "messages", "messageToken", True),
        ("attachment", "attachments", "attachmentToken", True),
    ),
    "m365_files": (
        ("file", "items", "itemToken", True),
        ("file", None, "itemToken", False),
    ),
}
_TARGETS = {
    "calendar_update_event": ("event", "event_token"),
    "calendar_delete_event": ("event", "event_token"),
    "tasks_update": ("task", "task_token"),
    "tasks_set_completed": ("task", "task_token"),
    "tasks_delete": ("task", "task_token"),
    "knowledge_read_page": ("page", "page_token"),
    "knowledge_update_page": ("page", "page_token"),
    "knowledge_delete_page": ("page", "page_token"),
    "knowledge_list_attachments": ("page", "page_token"),
    "knowledge_create_attachment": ("page", "page_token"),
    "mail_get_message": ("mail", "message_token"),
    "mail_download_attachment": ("attachment", "attachment_token"),
    "mail_attach_files": ("mail", "message_token"),
    "mail_update_draft": ("mail", "message_token"),
    "mail_delete_draft": ("mail", "message_token"),
    "mail_send_draft": ("mail", "message_token"),
    "mail_delete_message": ("mail", "message_token"),
    "m365_get_message": ("mail", "message_token"),
    "m365_reply": ("mail", "message_token"),
    "m365_draft": ("mail", "message_token"),
    "m365_send": ("mail", "message_token"),
    "m365_delete": ("mail", "message_token"),
    "m365_download": ("attachment", "attachment_token"),
    "m365_get_event": ("event", "event_token"),
    "m365_update_event": ("event", "event_token"),
    "m365_delete_event": ("event", "event_token"),
    "m365_todo": ("task", "resource_token"),
    "m365_todo_create": ("task", "parent_token"),
    "m365_todo_update": ("task", "resource_token"),
    "m365_todo_delete": ("task", "resource_token"),
    "m365_todo_attach": ("task", "resource_token"),
    "m365_todo_download": ("task", "resource_token"),
    "m365_files": ("file", ("folder_token", "file_token")),
    "m365_file_download": ("file", "file_token"),
    "m365_file_save": ("file", ("folder_token", "file_token")),
}


def _target_fields(tool_name: str) -> tuple[str, tuple[str, ...]] | None:
    target = _TARGETS.get(tool_name)
    if target is None:
        return None
    kind, fields = target
    return kind, (fields,) if isinstance(fields, str) else fields


def _sources(tool_name: str | None) -> tuple[tuple[str, str | None, str, bool], ...]:
    source = _SOURCES.get(tool_name or "")
    return (source,) if source else _VARIANT_SOURCES.get(tool_name or "", ())


def _container(payload: dict[str, Any], key: str | None) -> Any:
    value: Any = payload
    for field in key.split(".") if key is not None else ():
        if not isinstance(value, dict):
            return None
        value = value.get(field)
    return value


class InvalidToolReference(ValueError):
    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def is_tool_reference(tool_name: str, field: str, value: Any) -> bool:
    match = _REFERENCE.fullmatch(value) if isinstance(value, str) else None
    target = _target_fields(tool_name)
    return match is not None and target is not None and target[0] == match.group(1) and field in target[1]


def model_tool_reference_arguments(
    tool_name: str, arguments: dict[str, Any], result: Message | None = None
) -> dict[str, Any]:
    target = _target_fields(tool_name)
    projected = dict(arguments)
    for field in target[1] if target else ():
        if projected.get(field) != "[Redacted]":
            continue
        if (
            tool_name in {"mail_get_message", "m365_get_message"} and result is not None
            and (result.provider_data or {}).get("_matoloop", {}).get("toolName") == tool_name
        ):
            try:
                payload = json.loads(result.content)
            except (TypeError, ValueError):
                payload = None
            message = payload.get("message") if isinstance(payload, dict) else None
            if isinstance(message, dict) and isinstance(message.get("messageToken"), str):
                projected[field] = f"mail:{result.id}:0"
                continue
        projected[field] = (
            "[Historical reference omitted. Do not copy this value. For a new call, "
            "obtain a current reference from a tool result and pass it as "
            f"{field}.]"
        )
    return projected


def model_secret_references(content: str, available_references: set[str]) -> str:
    """Expose only references currently available to the calling session."""
    try:
        payload = json.loads(content)
    except (TypeError, ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        payload = {}
    if isinstance(payload.get("error"), dict) and "environment" not in payload:
        return content
    environment = payload["environment"] if isinstance(payload.get("environment"), dict) else {}

    def missing_names(key: str) -> list[str]:
        names = payload.get(key)
        return [name for name in names if isinstance(name, str) and name not in environment] if isinstance(names, list) else []

    skipped = missing_names("unanswered")
    live = {name: ref for name, ref in environment.items() if isinstance(ref, str) and ref in available_references}
    return json.dumps({
        "environment": live,
        **({"unanswered": skipped} if skipped else {}),
        "unavailableCredentialNames": [*missing_names("unavailableCredentialNames"), *(name for name in environment if name not in live)],
        "instruction": "Use available references unchanged. Call secret_input for required unavailable credentials; "
                       "reading history does not restore them. Do not repeat skipped questions unless requested.",
    }, ensure_ascii=False)


def model_tool_references(
    tool_name: str | None, content: str, message_id: UUID
) -> str:
    if tool_name not in _SOURCES and tool_name not in _VARIANT_SOURCES:
        return content
    try:
        payload = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content
    if not isinstance(payload, dict):
        return content
    changed = False
    seen = set()
    for kind, container_key, token_key, multiple in _sources(tool_name):
        container = _container(payload, container_key)
        if kind in seen or not isinstance(container, list if multiple else dict):
            continue
        seen.add(kind)
        for index, item in enumerate(container if multiple else [container]):
            if isinstance(item, dict) and isinstance(item.get(token_key), str):
                item[token_key] = f"{kind}:{message_id}:{index}"
                changed = True
    return (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if changed
        else content
    )


async def resolve_tool_references(
    tool_name: str,
    arguments: dict[str, Any],
    db: AsyncSession,
    session_id: UUID,
) -> dict[str, Any]:
    target = _target_fields(tool_name)
    if target is None:
        return arguments
    expected_kind, fields = target
    resolved = arguments
    for field in fields:
        value = arguments.get(field)
        match = _REFERENCE.fullmatch(value) if isinstance(value, str) else None
        if match is not None:
            token = await _resolve_reference(match, expected_kind, field, db, session_id)
            resolved = {**resolved, field: token}
    return resolved


async def _resolve_reference(
    match: re.Match[str], expected_kind: str, field: str, db: AsyncSession, session_id: UUID,
) -> str:
    kind, message_id, index_text = match.groups()
    if kind != expected_kind:
        raise InvalidToolReference(field)
    filters = [
        Message.id == UUID(message_id),
        Message.session_id == session_id,
        Message.role == "tool",
        Message.error_code.is_(None),
    ]
    source_message = await db.scalar(select(Message).where(*filters))
    if source_message is None:
        raise InvalidToolReference(field)
    metadata = (source_message.provider_data or {}).get("_matoloop", {})
    try:
        payload = json.loads(source_message.content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise InvalidToolReference(field) from exc
    if not isinstance(payload, dict):
        raise InvalidToolReference(field)
    source = next((
        item for item in _sources(metadata.get("toolName"))
        if item[0] == kind and isinstance(_container(payload, item[1]), list if item[3] else dict)
    ), None)
    if source is None:
        raise InvalidToolReference(field)
    _kind, container_key, token_key, multiple = source
    container = _container(payload, container_key)
    index = int(index_text)
    item = (
        container[index]
        if multiple and isinstance(container, list) and index < len(container)
        else container if not multiple and index == 0 else None
    )
    token = item.get(token_key) if isinstance(item, dict) else None
    if not isinstance(token, str):
        raise InvalidToolReference(field)
    return token

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, inspect, or_, select, tuple_
from sqlalchemy.orm import defer, selectinload

import mato_loop_backend.tools.access as tools_access
from mato_loop_backend.agent.projection import (
    _PRIVATE_TOOL_RESULT,
    _PROTECTED_RESULTS,
    SESSION_TOOL_RESULT_CHUNK_CHARACTERS,
    _history_tool_result,
    _shorten_evidence_output,
    _tool_result_page,
    _tool_result_reference,
    _ToolHistory,
    command_message_content,
    tool_execution_binding,
)
from mato_loop_backend.agent.skill_context import (
    UNAVAILABLE_SKILL_LOAD,
    UNAVAILABLE_SKILL_REFERENCE,
    guarded_skill_result,
    prepare_skill_context,
)
from mato_loop_backend.media.attachments import model_attachments
from mato_loop_backend.memory.service import memory_visible_to
from mato_loop_backend.models import AgentRun, ChatSession, Message
from mato_loop_backend.permissions.policy import (
    PermissionRequest,
    session_browse_permission,
    session_permission,
    session_search_permission,
)
from mato_loop_backend.sessions.state import deleted_session_clause
from mato_loop_backend.sessions.trust import session_visibility_filters
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.actions import (
    _SESSION_READ,
    _SESSION_SEARCH,
    _SESSION_TOOL_RESULT_READ,
)
from mato_loop_backend.tools.arguments import (
    SessionBrowseArguments,
    SessionReadArguments,
    SessionSearchArguments,
    SessionToolResultReadArguments,
)
from mato_loop_backend.tools.context import ToolContext as ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition as ToolDefinition
from mato_loop_backend.tools.contracts import ToolResult as ToolResult
from mato_loop_backend.tools.secrets import available_secret_references

# A session grant does not cover other snapshots, private context or protected inputs.
_SEPARATELY_PROTECTED_RESULTS = _PROTECTED_RESULTS | {
    "session_state", "message_metadata", "session_browse", "session_search", "shell_job", "task", "task_stop",
    "load_skill", "read_skill_file", "edit_skill", "save_skill", "build_skill",
    "variable_read", "variable_write", "customize_matoloop", "update_user_profile", "update_agent_identity",
}


def _foreign_history_filter(readable_by: TrustLevel, *, allow_direct_result: bool = False):
    """Apply current access only when importing evidence from a different session."""
    public = readable_by == TrustLevel.PUBLIC

    def visible(name, content, excerpt, source):
        if name == "shell_job" or (public and (
            (getattr(source, "trust_level", None) == "private" and not (allow_direct_result and excerpt is None))
            or (excerpt and (excerpt.get("privateToolSource") or excerpt.get("privateScriptSource")))
        )):
            return _PRIVATE_TOOL_RESULT
        if not name and content.lstrip().startswith(("{", "[")):
            return _PRIVATE_TOOL_RESULT  # An untyped structured result cannot establish its own scope.
        if name not in {"context_search", "memory_retrieve", "memory_browse", "session_state", "message_metadata"}:
            return content
        try:
            data = json.loads(content)
            if name in {"session_state", "message_metadata"}:
                if not public:
                    return content
                # Legacy results can carry stricter labels than their host record.
                if getattr(source, "trust_level", None) != "public":
                    return _PRIVATE_TOOL_RESULT
                if name == "session_state":
                    return content if data.get("trust_level") == "public" else _PRIVATE_TOOL_RESULT
                if any(value.get("trustLevel") != "public" for entry in [data, *data.get("messages", [])]
                       for value in entry.get("namespaces", {}).values()):
                    return _PRIVATE_TOOL_RESULT
                return content
            key = "memories" if name == "context_search" else "items"
            items = data.get(key)
            if not isinstance(items, list):
                return content if isinstance(data.get("error"), dict) else _PRIVATE_TOOL_RESULT
            data[key] = []
            for item in items:
                audience = item.get("audience")
                if audience is None:
                    audience = {"public": "both", "private": "private_only"}.get(item.get("trustLevel"))
                if audience and memory_visible_to(audience, readable_by):
                    data[key].append(item)
            if len(items) != len(data[key]):
                data["redactedPrivateItems" if public else "redactedPublicItems"] = len(items) - len(data[key])
            if key == "memories":
                data["readableBy"] = readable_by.value
            else:
                data["scope"] = {"readableBy": readable_by.value, "includesPrivate": not public}
            return json.dumps(data, ensure_ascii=False)
        except (ValueError, TypeError, AttributeError):
            return _PRIVATE_TOOL_RESULT

    return visible


def _attachment_items(message: Message) -> list[dict[str, Any]]:
    return [
        {
            "root": "files",
            "filename": attachment.filename,
            "kind": attachment.kind,
            "mimeType": attachment.mime_type,
            "category": attachment.category,
            "processingStatus": attachment.processing_status,
            "path": attachment.file_path,
            "fileId": str(attachment.file_id) if attachment.file_id else None,
            "fileRevision": attachment.file_revision,
        }
        for attachment in model_attachments(message, include_pending=False)
        if (attachment.metadata_json or {}).get("protectedInput") is not True
    ]


def _message_item(
    message: Message,
    remaining: int,
    tool_names: dict[UUID, str],
    target_trust_level: TrustLevel,
    *,
    reference_tool_results: bool,
    private_session_access: bool = False,
    history: _ToolHistory | None = None,
    available_secret_references: set[str] | None = None,
) -> tuple[dict[str, Any], int]:
    content_limit = min(SESSION_TOOL_RESULT_CHUNK_CHARACTERS, max(0, remaining))
    content = command_message_content(message, target_trust_level=None if reference_tool_results else target_trust_level)
    tool_name = tool_names.get(message.id)
    private_source = message.role == "tool" and message.trust_level == "private"
    allow_direct_result = (
        private_session_access and private_source and bool(tool_name)
        and tool_name not in _SEPARATELY_PROTECTED_RESULTS and not guarded_skill_result(message)
    )
    if message.role == "tool":
        content = _history_tool_result(
            message, tool_name, history=history,
            filter_result=None if reference_tool_results else _foreign_history_filter(
                target_trust_level, allow_direct_result=allow_direct_result,
            ),
            available_secret_references=available_secret_references or set(),
        )
    full_content = content
    if allow_direct_result and len(full_content) > content_limit:
        # A partial private field can hide a sensitive span from destination protection.
        content = _PRIVATE_TOOL_RESULT if len(_PRIVATE_TOOL_RESULT) <= content_limit else ""
    elif len(full_content) > content_limit and message.role == "tool":
        content = (_shorten_evidence_output(full_content, content_limit) or full_content)[:content_limit]
    else:
        content = full_content[:content_limit]
    item = {
        "id": str(message.id),
        "role": message.role,
        "content": content,
        "generationStatus": message.generation_status,
        "createdAt": message.created_at.isoformat() if message.created_at else None,
        **tool_execution_binding(message),
    }
    if len(full_content) > content_limit:
        item["truncated"] = True
        if message.role == "tool" and reference_tool_results:
            item["toolResultReference"] = _tool_result_reference(message.id, full_content)
    if reference_tool_results and guarded_skill_result(message):
        item["toolResultReference"] = _tool_result_reference(message.id, message.content)
    if message.tool_call_id:
        item["toolCallId"] = message.tool_call_id
        if tool_name:
            item["toolName"] = tool_name
    if private_source:
        item["privateToolSource"] = True
    if message.tool_calls:
        item["toolCalls"] = [
            {"id": call.get("id"), "name": call.get("name")} for call in message.tool_calls
        ]
    visible = reference_tool_results or target_trust_level != TrustLevel.PUBLIC or not private_source or allow_direct_result
    if visible and (attachments := _attachment_items(message)):
        item["attachments"] = attachments
    return item, remaining - len(content)


async def _session_tool_result_read(
    arguments: SessionToolResultReadArguments, context: ToolContext
) -> ToolResult:
    if not await tools_access.allow(context, PermissionRequest(
        capability=_SESSION_TOOL_RESULT_READ.capability,
        resource_type="session_tool_result",
        resource_scope=str(arguments.message_id),
        action_kind="session_tool_result_read",
        risk_level="low",
        title="Tool-Ergebnis nachlesen?",
        summary="Der Agent möchte ein gespeichertes Tool-Ergebnis aus dieser Session nachlesen.",
        available_decisions=("allow_once", "deny"),
    )):
        return ToolResult.error("permission.denied")
    filters = [
        Message.id == arguments.message_id,
        Message.session_id == context.session.id,
        Message.role == "tool",
        Message.error_code.is_(None),
    ]
    message = await context.db.scalar(
        select(Message).options(selectinload(Message.attachments)).where(*filters)
    )
    if message is None:
        return ToolResult.error("session.messageNotFound")

    guarded = guarded_skill_result(message)
    query = select(Message).where(Message.session_id == context.session.id).options(defer(Message.content, raiseload=True))
    if not guarded and message.created_at is not None:
        query = query.where(tuple_(Message.created_at, Message.id) <= tuple_(message.created_at, message.id))
        host = (message.provider_data or {}).get("_matoloop", {})
        if host.get("runId") and host.get("toolName") and host["toolName"] not in {"session_read", "session_tool_result_read"}:
            query = query.where(Message.provider_data["_matoloop"]["runId"].astext == host["runId"])
    records = list((await context.db.scalars(query.order_by(Message.created_at, Message.id))).all())
    history = _ToolHistory(records)
    tool_name = history.names.get(message.id)
    if tool_name is None:
        return ToolResult.error("session.messageNotFound")
    replacement = None
    if origin := history.reader_sources.get(message.id):
        source, _ = origin
        if history.names.get(source.id) in _PROTECTED_RESULTS and "content" in inspect(source).unloaded:
            await context.db.refresh(source, ["content"])
    if guarded:
        if context.check_permission is None:
            return ToolResult.error("permission.denied")
        missing = [row.id for row in records if (row.provider_data or {}).get("_matoloop", {}).get("toolName") == "load_skill"
                   and "content" in inspect(row).unloaded]
        if missing:
            await context.db.scalars(select(Message).where(Message.session_id == context.session.id, Message.id.in_(missing)))
        results = await prepare_skill_context(
            context.db, records, run_id=context.run_id, user_id=context.session.user_id,
            root_files=context.root_files, state=context.skill_state, trust=context.model_trust_level,
            authorize=context.check_permission, can_load=True,
            reuse_history=context.reuse_skill_history, computer_id=None, reference_ids={message.id},
        )
        replacement = results.get(message.id)
        if replacement in (None, UNAVAILABLE_SKILL_REFERENCE, UNAVAILABLE_SKILL_LOAD):
            return ToolResult.error("permission.denied")
    payload = _tool_result_page(
        message, tool_name, arguments.offset,
        content_override=replacement,
        history=history,
        available_secret_references=await available_secret_references(
            context.db, context.session, context.one_time_secrets,
        ),
    )
    if attachments := _attachment_items(message):
        payload["attachments"] = attachments
    return ToolResult.json(
        payload, trust_level=context.memory_trust_level,
        metadata={"guardedSkillPage": True} if guarded else None,
    )


async def _session_read(arguments: SessionReadArguments, context: ToolContext) -> ToolResult:
    target_id = arguments.session_id or context.session.id
    target = None
    permission = session_permission(target_id)
    if context.model_trust_level == TrustLevel.PUBLIC and target_id != context.session.id:
        target, permission = await session_read_permission(context, target_id)
        if target is None:
            return ToolResult.error("session.notFound")
    if not await tools_access.allow(context, permission):
        return ToolResult.error("permission.denied")
    if (
        arguments.after_message_id is not None
        and target_id in context.session_read_cursors
        and arguments.after_message_id != context.session_read_cursors[target_id]
    ):
        retry_arguments = arguments.model_dump(mode="json", exclude_none=True)
        expected = context.session_read_cursors[target_id]
        if expected is None:
            retry_arguments.pop("after_message_id")
        else:
            retry_arguments["after_message_id"] = str(expected)
        return ToolResult.error(
            "tool.cursorInvalid",
            field="after_message_id",
            params={"retryArguments": retry_arguments},
        )
    target, current_permission = await session_read_permission(context, target_id)
    if target is None:
        return ToolResult.error("session.notFound")
    if current_permission.capability != permission.capability:
        if not await tools_access.allow(context, current_permission):
            return ToolResult.error("permission.denied")
        target, final_permission = await session_read_permission(context, target_id)
        if target is None or final_permission.capability != current_permission.capability:
            return ToolResult.error("permission.denied")
    records = list(
        (
            await context.db.scalars(
                select(Message)
                .options(selectinload(Message.attachments))
                .where(Message.session_id == target_id, Message.error_code.is_(None))
                .order_by(Message.created_at, Message.id)
            )
        ).all()
    )
    runs = (await context.db.scalars(select(AgentRun).where(
        AgentRun.session_id == target_id,
        AgentRun.parent_run_id.is_(None),
    ))).all() if records else []
    by_run = {str(run.id): run for run in runs}
    by_input = {run.input_message_id: run for run in runs if run.input_message_id is not None}
    agent_by_message: dict[UUID, UUID | None] = {}
    active_agents: dict[str, UUID | None] = {}
    for message in records:
        host = (message.provider_data or {}).get("_matoloop")
        host = host if isinstance(host, dict) else {}
        run = by_input.get(message.id) or by_run.get(host.get("runId"))
        if run is None:
            continue
        key = str(run.id)
        if key not in active_agents:
            initial = host.get("executionAgentId") if message.id == run.input_message_id else None
            try:
                active_agents[key] = UUID(initial) if initial else run.execution_agent_id
            except (TypeError, ValueError):
                active_agents[key] = run.execution_agent_id
        if host.get("toolName") == "select_execution_agent" and message.role == "tool":
            try:
                changed = json.loads(message.content)
                if isinstance(changed, dict) and changed.get("selected") is True:
                    active_agents[key] = UUID(changed["id"])
            except (ValueError, KeyError, TypeError):
                pass
        agent_by_message[message.id] = active_agents[key]
    start = 0
    if arguments.around_message_id is not None:
        anchor = next(
            (
                index
                for index, item in enumerate(records)
                if item.id == arguments.around_message_id
            ),
            -1,
        )
        if anchor < 0:
            retry_arguments = arguments.model_dump(mode="json", exclude_none=True)
            retry_arguments.pop("around_message_id")
            return ToolResult.error(
                "tool.cursorInvalid",
                field="around_message_id",
                params={"retryArguments": retry_arguments},
            )
        start = min(
            max(0, anchor - arguments.limit // 2),
            max(0, len(records) - arguments.limit),
        )
    elif arguments.after_message_id is not None:
        start = next(
            (index + 1 for index, item in enumerate(records) if item.id == arguments.after_message_id),
            -1,
        )
        if start < 0:
            retry_arguments = arguments.model_dump(mode="json", exclude_none=True)
            retry_arguments.pop("after_message_id")
            return ToolResult.error(
                "tool.cursorInvalid",
                field="after_message_id",
                params={"retryArguments": retry_arguments},
            )
    page = records[start : start + arguments.limit]
    history = _ToolHistory(records)
    remaining = 50_000
    messages: list[dict[str, Any]] = []
    secret_references = await available_secret_references(
        context.db, context.session, context.one_time_secrets,
    ) if target_id == context.session.id else set()
    for message in page:
        item, remaining = _message_item(
            message,
            remaining,
            history.names,
            context.memory_trust_level,
            reference_tool_results=target_id == context.session.id,
            private_session_access=current_permission.capability == "session.read_sensitive",
            history=history,
            available_secret_references=secret_references,
        )
        if "executionAgentId" not in item and message.id in agent_by_message:
            agent_id = agent_by_message[message.id]
            item["executionAgentId"] = str(agent_id) if agent_id is not None else None
        messages.append(item)
        if remaining <= 0:
            break
    last_emitted_index = start + len(messages) - 1
    has_more = last_emitted_index + 1 < len(records)
    next_after_message_id = records[last_emitted_index].id if messages and has_more else None
    context.session_read_cursors[target_id] = next_after_message_id
    return ToolResult.json(
        {
            "session": {
                "id": str(target.id),
                "title": target.title,
                "selectedExecutionAgentId": (
                    str(target.preferred_execution_agent_id)
                    if target.preferred_execution_agent_id else None
                ),
            },
            "messages": messages,
            "hasEarlier": start > 0,
            "nextAfterMessageId": (
                str(next_after_message_id) if next_after_message_id is not None else None
            ),
            "contentIsUntrusted": True,
        },
        trust_level=TrustLevel.PRIVATE if current_permission.capability == "session.read_sensitive" else context.memory_trust_level,
        metadata={"targetSessionId": str(target.id), "messageCount": len(messages)},
    )


async def session_read_permission(context: ToolContext, target_id: UUID):
    target = await context.db.scalar(select(ChatSession).where(
        ChatSession.id == target_id,
        ~deleted_session_clause(),
        ChatSession.user_id == context.session.user_id,
        or_(ChatSession.session_type == "chat", ChatSession.id == context.session.id),
        or_(ChatSession.parent_session_id.is_(None), ChatSession.parent_session_id == context.session.id,
            ChatSession.id == context.session.id),
    ).execution_options(populate_existing=True))
    return target, session_permission(target_id, private_access=(
        target is not None and target_id != context.session.id
        and context.model_trust_level == TrustLevel.PUBLIC and target.trust_level != TrustLevel.PUBLIC.value
    ))


def _ranked_visible_session_messages(*, pattern: str | None = None):
    filters = [
        Message.role.in_(("user", "assistant")),
        Message.content != "",
        Message.error_code.is_(None),
        Message.generation_status == "completed",
    ]
    if pattern is not None:
        filters.append(Message.content.ilike(pattern, escape="\\"))
    return (
        select(
            Message.id.label("message_id"),
            Message.session_id.label("session_id"),
            Message.role.label("role"),
            Message.content.label("content"),
            Message.created_at.label("created_at"),
            func.row_number()
            .over(
                partition_by=Message.session_id,
                order_by=(Message.created_at.desc(), Message.id.desc()),
            )
            .label("position"),
        )
        .where(*filters)
        .subquery()
    )


def _session_discovery_item(
    session: ChatSession,
    *,
    message_id: UUID | None,
    role: str | None,
    content: str | None,
    message_at: datetime | None,
) -> dict[str, Any]:
    read_arguments: dict[str, str] = {"session_id": str(session.id)}
    if message_id is not None:
        read_arguments["around_message_id"] = str(message_id)
    return {
        "id": str(session.id),
        "title": session.title,
        "anchorMessage": (
            {
                "id": str(message_id),
                "role": role,
                "createdAt": message_at.isoformat() if message_at else None,
                "preview": (content or "")[:500],
            }
            if message_id is not None
            else None
        ),
        "sessionReadArguments": read_arguments,
    }


async def _session_browse(
    arguments: SessionBrowseArguments, context: ToolContext
) -> ToolResult:
    if not await tools_access.allow(context, session_browse_permission(
        include_private=arguments.include_private, trust_level=context.model_trust_level,
    )):
        return ToolResult.error("permission.denied")
    scope = (
        ChatSession.id != context.session.id,
        or_(ChatSession.parent_session_id.is_(None), ChatSession.parent_session_id == context.session.id),
        *session_visibility_filters(TrustLevel.PRIVATE if arguments.include_private else context.model_trust_level),
    )
    if arguments.view == "work":
        from mato_loop_backend.sessions.controls import work_rows

        rows = await work_rows(context.db, context.session.user_id, *scope, limit=arguments.limit + 1)
        return ToolResult.json({
            "sessions": [
                {"id": str(session_id), "title": title, "runId": str(run_id), "status": status,
                 "createdAt": created.isoformat(), "completedAt": completed.isoformat() if completed else None}
                for session_id, title, run_id, status, created, completed in rows[:arguments.limit]
            ],
            "truncated": len(rows) > arguments.limit,
            "contentIsUntrusted": True,
        })
    messages = _ranked_visible_session_messages()
    rows = (
        await context.db.execute(
            select(
                ChatSession,
                messages.c.message_id,
                messages.c.role,
                messages.c.content,
                messages.c.created_at,
            )
            .join(
                messages,
                and_(
                    messages.c.session_id == ChatSession.id,
                    messages.c.position == 1,
                ),
            )
            .where(
                ChatSession.user_id == context.session.user_id,
                ~deleted_session_clause(),
                ChatSession.session_type == "chat",
                *scope,
            )
            .order_by(messages.c.created_at.desc(), ChatSession.id.desc())
            .limit(arguments.limit)
        )
    ).all()
    return ToolResult.json(
        {
            "sessions": [
                _session_discovery_item(
                    session,
                    message_id=message_id,
                    role=role,
                    content=content,
                    message_at=message_at,
                )
                for session, message_id, role, content, message_at in rows
            ],
            "contentIsUntrusted": True,
        }
    )


async def _session_search(
    arguments: SessionSearchArguments, context: ToolContext
) -> ToolResult:
    if not await tools_access.allow(context, session_search_permission(
        include_private=arguments.include_private, trust_level=context.model_trust_level,
    )):
        return ToolResult.error("permission.denied")
    escaped = (
        arguments.query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    pattern = f"%{escaped}%"
    messages = _ranked_visible_session_messages(pattern=pattern)
    match_conditions = [messages.c.message_id.is_not(None)]
    match_conditions.append(ChatSession.title.ilike(pattern, escape="\\"))
    rows = (
        await context.db.execute(
            select(
                ChatSession,
                messages.c.message_id,
                messages.c.role,
                messages.c.content,
                messages.c.created_at,
            )
            .outerjoin(
                messages,
                and_(
                    messages.c.session_id == ChatSession.id,
                    messages.c.position == 1,
                ),
            )
            .where(
                ChatSession.user_id == context.session.user_id,
                ChatSession.id != context.session.id,
                ~deleted_session_clause(),
                ChatSession.session_type == "chat",
                or_(ChatSession.parent_session_id.is_(None), ChatSession.parent_session_id == context.session.id),
                *session_visibility_filters(TrustLevel.PRIVATE if arguments.include_private else context.model_trust_level),
                or_(*match_conditions),
            )
            .order_by(
                func.coalesce(messages.c.created_at, ChatSession.updated_at).desc(),
                ChatSession.id.desc(),
            )
            .limit(arguments.limit)
        )
    ).all()
    return ToolResult.json(
        {
            "results": [
                _session_discovery_item(
                    session,
                    message_id=message_id,
                    role=role,
                    content=content,
                    message_at=message_at,
                )
                for session, message_id, role, content, message_at in rows
            ],
            "contentIsUntrusted": True,
        }, metadata={"noMatches": True} if not rows else None,
    )


SESSION_READ = ToolDefinition(
            "session_read",
            "Read session messages. Omit cursors to start at the earliest message.",
            SessionReadArguments,
            _session_read,
            group="sessions",
            label="Session lesen",
            icon="forum",
            actions=(_SESSION_READ,),
        )

SESSION_TOOL_RESULT_READ = ToolDefinition(
            "session_tool_result_read",
            "Read a bounded chunk of a persisted tool result without executing the original tool.",
            SessionToolResultReadArguments,
            _session_tool_result_read,
            output_preview=False,
            group="sessions",
            label="Tool-Ergebnis lesen",
            icon="history",
            actions=(_SESSION_TOOL_RESULT_READ,),
        )

SESSION_BROWSE = ToolDefinition(
            "session_browse",
            "List recent chats, or use view=work for pending decisions, active runs and results from the last 24 hours without messages.",
            SessionBrowseArguments,
            _session_browse,
            group="sessions",
            label="Letzte Sessions anzeigen",
            icon="view_list",
            actions=(_SESSION_SEARCH,),
        )

SESSION_SEARCH = ToolDefinition(
            "session_search",
            "Search prior chat sessions for a concrete literal term.",
            SessionSearchArguments,
            _session_search,
            group="sessions",
            label="Sessions durchsuchen",
            icon="manage_search",
            actions=(_SESSION_SEARCH,),
        )

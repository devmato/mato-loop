"""Collect invalidations for ORM and bulk writes in the committing transaction."""

from __future__ import annotations

from collections import defaultdict
from functools import cache
from uuid import UUID

from sqlalchemy import event, inspect, literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql.elements import BindParameter, Null

from mato_loop_backend.change_events import PROJECT_RESOURCES, change_events

_PENDING = "change_events"
_PUSH_SYNC = "_push_sync"
_VOICE_TASK_FIELDS = {"source_session_id", "run_id", "status", "active"}
_AGENT_RUNTIME_FIELDS = {"last_connected_at", "updated_at", "operations", "revision"}
_CODING_BINDING_FIELDS = {"coding_workspace_key", "coding_integration_id", "coding_project_key"}
_CODING_MODEL_FIELDS = {
    "coding_analysis_model_key", "coding_analysis_model_variant",
    "coding_execution_model_key", "coding_execution_model_variant",
}


class ChangeTrackingSession(Session):
    pass


@cache
def _sources():
    # Imported lazily because model registration also imports database services.
    from mato_loop_backend.models import (
        AgentRun,
        ApprovalRequest,
        Automation,
        AutomationRun,
        AutomationSchedule,
        ChatSession,
        ContextSummary,
        ExecutionAgent,
        MemoryRecord,
        MemorySourceMessage,
        Message,
        Notification,
        PermissionGrant,
        Project,
        ProjectPlan,
        ProjectPlanExecution,
        QuestionRequest,
        QueuedMessage,
        SettingRecord,
        VoiceDelegation,
    )

    return {
        ChatSession: ("sessions", ChatSession, "id"),
        Message: ("messages", ChatSession, "session_id"),
        ContextSummary: ("messages", ChatSession, "session_id"),
        AgentRun: ("sessions", ChatSession, "session_id"),
        QueuedMessage: ("message_queue", ChatSession, "session_id"),
        ApprovalRequest: ("approvals", ApprovalRequest, "id"),
        QuestionRequest: ("questions", ChatSession, "session_id"),
        PermissionGrant: ("permissions", ChatSession, "session_id"),
        Notification: ("notifications", Notification, "id"),
        MemoryRecord: ("approvals", MemoryRecord, "id"),
        MemorySourceMessage: ("approvals", MemoryRecord, "memory_id"),
        Project: ("projects", Project, "id"),
        ProjectPlan: ("coding_plans", Project, "project_id"),
        ProjectPlanExecution: ("coding_executions", Project, "project_id"),
        VoiceDelegation: ("voice_tasks", ChatSession, "source_session_id"),
        ExecutionAgent: ("execution_agents", ExecutionAgent, "id"),
        Automation: ("automations", Automation, "id"),
        AutomationRun: ("automations", Automation, "automation_id"),
        AutomationSchedule: ("automations", Automation, "automation_id"),
        SettingRecord: ("all", SettingRecord, "id"),
    }


def record_change(session: Session | AsyncSession, user_id: UUID | None, resource: str, resource_id: UUID | None = None) -> None:
    if isinstance(session, AsyncSession):
        session = session.sync_session
    pending = session.info.setdefault(_PENDING, {}).setdefault(session.get_nested_transaction(), defaultdict(set))
    pending[user_id].add((resource, resource_id))


def _record_project(session: Session, user_id: UUID, project_id: UUID | None) -> None:
    if project_id is not None:
        record_change(session, user_id, "project_summaries", project_id)


def _voice_sources():
    from mato_loop_backend.models import ChatSession, VoiceDelegation

    return select(ChatSession.user_id, ChatSession.id).join(
        VoiceDelegation,
        (ChatSession.id == VoiceDelegation.source_session_id) & (ChatSession.user_id == VoiceDelegation.user_id),
    )


def _hint_id(owner, resource, owner_id):
    from mato_loop_backend.models import ChatSession

    return owner_id if owner is ChatSession or resource in PROJECT_RESOURCES else None


@event.listens_for(ChangeTrackingSession, "before_flush")
def _collect_changes(session: Session, _context, _instances) -> None:
    from mato_loop_backend.models import (
        AgentRun,
        ChatSession,
        ExecutionAgent,
        Message,
        Project,
        ProjectPlanExecution,
        QuestionRequest,
        SettingRecord,
        VoiceDelegation,
    )
    from mato_loop_backend.models.agent import TBS_CUSTOMER_QUESTION_ID

    related = defaultdict(set)
    voice_owners = defaultdict(set)
    voice_run_ids = set()
    voice_run_sessions = set()
    for item in set(session.new) | set(session.dirty) | set(session.deleted):
        source = _sources().get(type(item))
        if source is None or (item in session.dirty and not session.is_modified(item, include_collections=False)):
            continue
        if isinstance(item, Message) and item.role == "tool":
            if item in session.new and item.session_id and isinstance(item.provider_data, dict):
                runtime = item.provider_data.get("_matoloop")
                if isinstance(runtime, dict) and runtime.get("toolName") == "todo_write" and not item.error_code:
                    related[("voice_progress", ChatSession)].add(item.session_id)
            continue
        resource, owner, key = source
        if isinstance(item, Message) and item in session.new:
            resource = "message_insert"
        changed = (
            {attr.key for attr in inspect(item).attrs if attr.history.has_changes()}
            if item in session.dirty else set()
        )
        if resource in {"notifications", "approvals", "questions"} and (
            item in session.deleted or "read_at" in changed or "status" in changed
        ):
            if owner is type(item):
                record_change(session, item.user_id, _PUSH_SYNC)
            elif getattr(item, key) is not None:
                related[(_PUSH_SYNC, owner)].add(getattr(item, key))
        if isinstance(item, AgentRun):
            if item in session.dirty and "status" not in changed:
                continue
            if item.id is not None and item.session_id is not None:
                voice_run_ids.add(item.id)
                voice_run_sessions.add(item.session_id)
        if isinstance(item, VoiceDelegation):
            if item in session.dirty and not changed & _VOICE_TASK_FIELDS:
                continue
            if item.source_session_id is not None:
                voice_owners[item.source_session_id].add(item.user_id)
        if isinstance(item, ExecutionAgent) and item in session.dirty and changed <= _AGENT_RUNTIME_FIELDS:
            continue
        if isinstance(item, ChatSession) and "support_state" in changed:
            record_change(session, item.user_id, "tbs_desk", item.id)
        if isinstance(item, QuestionRequest) and (item not in session.dirty or "status" in changed):
            if any(question.get("id") == TBS_CUSTOMER_QUESTION_ID for question in item.questions):
                related[("tbs_desk", ChatSession)].add(item.session_id)
        if isinstance(item, Project):
            if changed & _CODING_BINDING_FIELDS:
                record_change(session, item.user_id, "coding_plans", item.id)
            if changed & (_CODING_BINDING_FIELDS | {"coding_queue_pause_reason"}):
                record_change(session, item.user_id, "coding_executions", item.id)
            if changed & _CODING_MODEL_FIELDS:
                record_change(session, item.user_id, "coding_models", item.id)
        if isinstance(item, ProjectPlanExecution) and "status" in changed and item.status == "completed":
            related[("coding_files", Project)].add(item.project_id)
        if isinstance(item, SettingRecord) and item.key == "user-preferences" and item in session.dirty:
            previous = inspect(item).attrs.data.history.deleted
            if previous:
                fields = {"session_tabs", "control_center_open"}
                if {k: v for k, v in previous[0].items() if k not in fields} == {
                    k: v for k, v in item.data.items() if k not in fields
                }:
                    resource = "workspace"
        if owner is type(item):
            if item in session.deleted and resource in {"sessions", "projects"}:
                resource = "all"
            record_change(session, item.user_id, resource, _hint_id(owner, resource, item.id))
            if owner is ChatSession and item not in session.deleted:
                _record_project(session, item.user_id, item.project_id)
                history = inspect(item).attrs.project_id.history
                if history.has_changes() and item not in session.new:
                    # Assignment to an unloaded attribute does not retain its old value.
                    old_project_id = history.deleted[0] if history.deleted else session.scalar(
                        select(ChatSession.project_id).where(
                            ChatSession.id == item.id, ChatSession.user_id == item.user_id,
                        )
                    )
                    _record_project(session, item.user_id, old_project_id)
        else:
            resource_id = getattr(item, key)
            if resource_id is not None:
                related[(resource, owner)].add(resource_id)
    if voice_run_ids:
        # Voice delegates work in the source chat. Bound the lookup by its indexed session ID.
        statement = _voice_sources().where(
            ChatSession.id.in_(voice_run_sessions), VoiceDelegation.run_id.in_(voice_run_ids),
        )
        for user_id, session_id in session.execute(statement):
            record_change(session, user_id, "voice_tasks", session_id)
    for (resource, owner), ids in related.items():
        affects_project = owner is ChatSession and resource in {"messages", "message_insert", "questions", "permissions"}
        for item in session.new:
            if isinstance(item, owner) and item.id in ids:
                if resource != "voice_tasks" or item.user_id in voice_owners[item.id]:
                    record_change(session, item.user_id, resource, _hint_id(owner, resource, item.id))
                if affects_project:
                    _record_project(session, item.user_id, item.project_id)
                ids.discard(item.id)
        if not ids:
            continue
        statement = select(owner.id, owner.user_id, owner.project_id if affects_project else literal(None))
        for owner_id, user_id, project_id in session.execute(statement.where(owner.id.in_(ids))):
            if resource != "voice_tasks" or user_id in voice_owners[owner_id]:
                record_change(session, user_id, resource, _hint_id(owner, resource, owner_id))
            if affects_project:
                _record_project(session, user_id, project_id)


@event.listens_for(ChangeTrackingSession, "do_orm_execute")
def _collect_bulk_changes(state: ORMExecuteState) -> None:
    if not (state.is_update or state.is_delete) or state.bind_mapper is None:
        return
    model = state.bind_mapper.class_
    source = _sources().get(model)
    if source is None:
        return
    from mato_loop_backend.models import (
        AgentRun,
        ChatSession,
        ExecutionAgent,
        Message,
        Project,
        QuestionRequest,
        VoiceDelegation,
    )
    from mato_loop_backend.models.agent import TBS_CUSTOMER_QUESTION_ID

    resource, owner, key = source
    if model is ChatSession and state.is_update and state.execution_options.get("matoloop_session_read"):
        resource = "session_read"
    if state.is_delete and resource in {"sessions", "projects"}:
        resource = "all"
    statement = select(
        owner.user_id, owner.id if owner is ChatSession or owner is Project else literal(None),
        owner.project_id if owner is ChatSession else literal(None),
    )
    if owner is not model:
        statement = statement.join(model, owner.id == getattr(model, key))
    if state.statement.whereclause is not None:
        statement = statement.where(state.statement.whereclause)
    if model is Message:
        statement = statement.where(Message.role != "tool")
    if model is VoiceDelegation:
        statement = statement.where(ChatSession.user_id == VoiceDelegation.user_id)
    values = dict(state.statement._values or state.statement._ordered_values or ()) if state.is_update else {}
    parameters = state.parameters if state.is_executemany else [state.parameters or {}]
    for params in parameters:
        columns = {getattr(column, "key", column) for column in values} | params.keys()
        if state.is_update and (
            (model is ExecutionAgent and columns <= _AGENT_RUNTIME_FIELDS | {"id"})
            or (model is VoiceDelegation and not columns & _VOICE_TASK_FIELDS)
        ):
            continue
        affected = statement
        predicates = []
        if state.statement.whereclause is not None:
            predicates.append(state.statement.whereclause)
        # Bulk-by-primary-key writes carry their predicates in the parameter list.
        if state.is_executemany and "id" in params:
            predicates.append(model.id == params["id"])
            affected = affected.where(predicates[-1])
        destination = None
        unknown_destination = False
        if model is ChatSession and state.is_update:
            for column, value in values.items():
                if getattr(column, "key", column) != "project_id":
                    continue
                if isinstance(value, BindParameter) and value.callable is None:
                    if value.key in params:
                        destination = params[value.key]
                    elif not value.required:
                        destination = value.value
                    else:
                        unknown_destination = True
                elif not isinstance(value, Null):
                    unknown_destination = True
            if "project_id" in params:
                destination = params["project_id"]
            if destination is not None and not isinstance(destination, UUID):
                unknown_destination = True
        for user_id, owner_id, project_id in state.session.execute(affected.distinct(), params):
            record_change(state.session, user_id, resource, _hint_id(owner, resource, owner_id))
            if resource in {"notifications", "approvals", "questions"} and (
                state.is_delete or "read_at" in columns or "status" in columns
            ):
                record_change(state.session, user_id, _PUSH_SYNC)
            if model is ChatSession and "support_state" in columns:
                record_change(state.session, user_id, "tbs_desk", owner_id)
            if model is Project and columns & _CODING_BINDING_FIELDS:
                record_change(state.session, user_id, "coding_plans", owner_id)
            if model is Project and columns & (_CODING_BINDING_FIELDS | {"coding_queue_pause_reason"}):
                record_change(state.session, user_id, "coding_executions", owner_id)
            if model is Project and columns & _CODING_MODEL_FIELDS:
                record_change(state.session, user_id, "coding_models", owner_id)
            if owner is ChatSession and (model is ChatSession or model is Message) and resource != "all":
                _record_project(state.session, user_id, project_id)
                if unknown_destination:
                    record_change(state.session, user_id, "projects")
                else:
                    _record_project(state.session, user_id, destination)
        if model is QuestionRequest and (state.is_delete or "status" in columns):
            tbs = affected.where(QuestionRequest.questions.contains([{"id": TBS_CUSTOMER_QUESTION_ID}]))
            for user_id, session_id, _ in state.session.execute(tbs.distinct(), params):
                record_change(state.session, user_id, "tbs_desk", session_id)
        if model is AgentRun and (state.is_delete or "status" in columns):
            voice = _voice_sources().join(AgentRun, AgentRun.id == VoiceDelegation.run_id).where(
                ChatSession.id == AgentRun.session_id, *predicates,
            )
            for user_id, session_id in state.session.execute(voice.distinct(), params):
                record_change(state.session, user_id, "voice_tasks", session_id)


@event.listens_for(ChangeTrackingSession, "after_commit")
def _publish_changes(session: Session) -> None:
    if nested := session.get_nested_transaction():
        scopes = session.info.get(_PENDING, {})
        parent = nested.parent
        pending = scopes.pop(nested, {})
        if pending:
            outer = scopes.setdefault(parent if parent.nested else None, defaultdict(set))
            for user_id, changes in pending.items():
                outer[user_id].update(changes)
        return
    for user_id, changes in session.info.pop(_PENDING, {}).get(None, {}).items():
        sync = {change for change in changes if change[0] == _PUSH_SYNC}
        if sync and user_id is not None:
            from mato_loop_backend.notifications import NotificationService

            NotificationService.schedule_push_sync(user_id)
        changes.difference_update(sync)
        change_events.publish(user_id, changes)


@event.listens_for(ChangeTrackingSession, "after_transaction_end")
def _discard_changes(session: Session, transaction) -> None:
    if transaction.nested:
        session.info.get(_PENDING, {}).pop(transaction, None)
    elif transaction.parent is None:
        session.info.pop(_PENDING, None)

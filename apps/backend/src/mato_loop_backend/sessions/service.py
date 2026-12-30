from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from sqlalchemy import (
    JSON,
    String,
    Uuid,
    and_,
    case,
    delete,
    func,
    literal,
    literal_column,
    or_,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only, selectinload

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_timing import run_timing_payload
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.agent.session_settings import RunSessionSettings
from mato_loop_backend.agent.todos import todo_snapshot
from mato_loop_backend.automations import automation_impact_token
from mato_loop_backend.chat_history import ChatHistoryService
from mato_loop_backend.diagnostics.timing import (
    request_counter,
    request_phase,
    serialization_timing,
)
from mato_loop_backend.execution import (
    DirectoryResult,
    ExecutionClient,
    ExecutionClientError,
    execution_agent_connections,
)
from mato_loop_backend.execution.client import _absolute_path
from mato_loop_backend.execution.paths import is_absolute_path, within
from mato_loop_backend.execution.provisioning import (
    enabled,
    ensure_awake,
    group_allows_computer,
    owned_computer,
)
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.files.storage import SessionMoveReceipt, SessionStorageError
from mato_loop_backend.group_access import require_group_permission
from mato_loop_backend.media.attachments import AttachmentInput, AttachmentService
from mato_loop_backend.memory.episode_indexing import EpisodeIndexService
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    Automation,
    AutomationRun,
    ChatSession,
    ContextSummary,
    ExecutionAgent,
    MemoryMode,
    Message,
    MessageAttachment,
    PermissionGrant,
    Project,
    QuestionRequest,
    SettingRecord,
    TitleGenerationStatus,
    UserAccount,
)
from mato_loop_backend.notifications import run_notification_mode
from mato_loop_backend.permissions.policy import execution_directory_scope
from mato_loop_backend.permissions.resolution import tool_execution_policy
from mato_loop_backend.sessions.state import project_session_clause
from mato_loop_backend.settings import (
    AgentProfileUnavailable,
    AiSettings,
    InstanceLimits,
    SettingsStore,
    ToolExecutionPolicy,
    apply_session_ai,
    effective_model_trust,
    load_agent_profile,
    load_agent_profile_tools,
    load_effective_ai,
)
from mato_loop_backend.settings.effective import default_agent_profile_id, session_model_trust
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    PLAN_PROFILE_ID,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
)
from mato_loop_backend.settings.session_profiles import SessionProfileSnapshot
from mato_loop_backend.voice.admission import is_voice_run

from .cleanup import clear_session_state, descendant_sessions
from .trust import handoff_model_binding

logger = logging.getLogger(__name__)
VISIBLE_MESSAGE_ROLES = ("user", "assistant")
ACTIVE_RUN_STATUSES = ("queued", "running", "waiting_approval", "waiting_input")
_MESSAGE_PAGE_BYTES = 192_000
_HISTORY_PREVIEW_SECTIONS = 6
_HISTORY_PREVIEW_CARRIERS = 120
_FIRST_VIEW_SECTIONS = 2
_FIRST_VIEW_CARRIERS = 36
_FIRST_VIEW_BYTES = 48_000


PayloadSerializer = Callable[..., Awaitable[dict[str, Any]]]
MessageSerializer = Callable[..., dict[str, Any]]


class SessionServiceError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        *,
        field: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.field = field
        self.params = params


async def delete_session_browser_data(
    db: AsyncSession, item: ChatSession, *, required: bool = True,
) -> None:
    from mato_loop_backend.execution.browsers import browser_coordinator

    try:
        await browser_coordinator.delete_profile(db, item, required=required)
    except ExecutionClientError as exc:
        raise SessionServiceError(409, exc.code, params=exc.params) from exc


ModelContext = dict[str, int | str | dict[str, int]]


def _latest_model_context(provider_data: Any) -> ModelContext | None:
    runtime_data = provider_data.get("_matoloop") if isinstance(provider_data, dict) else None
    performance = runtime_data.get("performance") if isinstance(runtime_data, dict) else None
    if not isinstance(performance, dict):
        return None
    estimated = performance.get("estimatedInputTokens")
    budget = performance.get("inputBudgetTokens")
    if type(estimated) is not int or estimated < 0 or type(budget) is not int or budget <= 0:
        return None
    model_name = runtime_data.get("modelName")
    measurement: ModelContext = {
        "estimatedInputTokens": estimated,
        "inputBudgetTokens": budget,
        **({"modelName": model_name} if isinstance(model_name, str) and model_name else {}),
    }
    parts = performance.get("breakdown")
    if (isinstance(parts, dict) and parts and all(type(value) is int and value >= 0 for value in parts.values())
            and sum(parts.values()) == estimated):
        measurement["breakdown"] = parts
    if isinstance(usage := provider_data.get("usage"), dict):
        input_tokens, cached_tokens = usage.get("input_tokens"), usage.get("cached_input_tokens")
        if type(input_tokens) is int and type(cached_tokens) is int and input_tokens > 0 and 0 <= cached_tokens <= input_tokens:
            measurement["cacheHitPercentage"] = round(100 * cached_tokens / input_tokens)
    return measurement


def model_available(ai: AiSettings, model_id: UUID | None) -> bool:
    if model_id is None:
        return False
    model = next(
        (
            item
            for item in ai.models
            if item.id == model_id
            and item.enabled
            and item.availability != ModelAvailability.MISSING
            and ModelCapability.CHAT in item.capabilities
        ),
        None,
    )
    if model is None:
        return False
    provider = next(
        (item for item in ai.providers if item.id == model.provider_id and item.enabled), None
    )
    if provider is None:
        return False
    return provider.adapter_type != "openai-codex" or provider.credential_id is not None


def model_supports_tools(ai: AiSettings, model_id: UUID | None) -> bool:
    return any(
        item.id == model_id
        and ModelCapability.CHAT in item.capabilities
        and item.supports_tools
        for item in ai.models
    )


def model_for_session(ai: AiSettings, model_id: UUID | None):
    return next(
        (
            item
            for item in ai.models
            if item.id == model_id and ModelCapability.CHAT in item.capabilities
        ),
        None,
    )


def provider_for_session(ai: AiSettings, model):
    if model is None:
        return None
    return next((item for item in ai.providers if item.id == model.provider_id), None)


async def validate_agent_profile(
    db: AsyncSession, user_id: UUID, profile_id: UUID | None, *, for_update: bool = True,
) -> None:
    try:
        profile = await load_agent_profile(db, user_id, profile_id, for_update=for_update)
        if not profile.enabled:
            raise AgentProfileUnavailable
    except AgentProfileUnavailable as exc:
        raise SessionServiceError(
            409,
            "agentProfile.selectedUnavailable",
            field="agentProfileId",
        ) from exc


async def execution_home(
    db: AsyncSession, agent: ExecutionAgent, *, switching_computer: bool = False,
) -> str | None:
    del db
    if agent.home_directory is None:
        return None
    snapshot = execution_agent_connections.snapshot(agent.id)
    if snapshot is not None and "filesystem.resolve" in snapshot:
        try:
            result = await ExecutionClient(agent.id, snapshot).request(
                "filesystem.resolve", {"path": agent.home_directory}, DirectoryResult
            )
        except ExecutionClientError as exc:
            if switching_computer and (exc.code.startswith("executionAgent.") or exc.code == "maintenance.busy"):
                raise SessionServiceError(409, exc.code, field="currentDirectory") from exc
            return None
        assert isinstance(result, DirectoryResult)
        return result.path if result.path == agent.home_directory else None
    return agent.home_directory


def _path_is_within(path: str, parent: str) -> bool:
    return within(path, parent)


def execution_filesystem_policy(agent: ExecutionAgent, path: str) -> str:
    at_home = agent.home_directory is not None and _path_is_within(path, agent.home_directory)
    return agent.home_filesystem_policy if at_home else agent.external_filesystem_policy


async def add_directory_grant(
    db: AsyncSession,
    session_id: UUID,
    agent_id: UUID | None,
    path: str | None,
    policy: str | None,
    agent_profile_id: UUID | None,
    trust_level: str | None,
) -> None:
    if agent_id is None or path is None or policy not in {"auto", "ask"} or trust_level is None:
        return
    scope = execution_directory_scope(agent_id, path)
    existing = await db.scalar(
        select(PermissionGrant.id).where(
            PermissionGrant.session_id == session_id,
            PermissionGrant.run_id.is_(None),
            PermissionGrant.capability == "execution.directory",
            PermissionGrant.resource_type == "execution_directory",
            PermissionGrant.resource_scope == scope,
            PermissionGrant.agent_profile_id == agent_profile_id,
            PermissionGrant.trust_level == trust_level,
        )
    )
    if existing is None:
        db.add(
            PermissionGrant(
                session_id=session_id,
                capability="execution.directory",
                resource_type="execution_directory",
                resource_scope=scope,
                agent_profile_id=agent_profile_id,
                trust_level=trust_level,
            )
        )


async def validate_execution_preferences(
    db: AsyncSession,
    user_id: UUID,
    agent_id: UUID | None,
    current_directory: str | None,
    *,
    defer_unavailable: bool = False,
    switching_computer: bool = False,
) -> tuple[str | None, str | None]:
    if agent_id is None:
        if current_directory is not None:
            raise SessionServiceError(
                400, "session.invalidWorkingDirectory", field="currentDirectory"
            )
        return None, None
    agent = await db.scalar(
        select(ExecutionAgent).where(
            ExecutionAgent.id == agent_id, ExecutionAgent.user_id == user_id
        )
    )
    if agent is None or not await enabled(db, agent):
        raise SessionServiceError(
            404, "executionAgent.notFound", field="preferredExecutionAgentId"
        )
    unavailable = agent.revoked_at is not None
    if unavailable and not defer_unavailable:
        raise SessionServiceError(
            409, "executionAgent.revoked", field="preferredExecutionAgentId"
        )
    # Switches already woke the target before recording its revision and generation.
    if not switching_computer and not unavailable:
        unavailable = not await ensure_awake(db, agent)
        if unavailable and (not defer_unavailable or agent.user_id != user_id):
            raise SessionServiceError(409, "executionAgent.unavailable", field="currentDirectory")
    snapshot = execution_agent_connections.snapshot(agent.id)
    if switching_computer and snapshot is None:
        raise SessionServiceError(409, "executionAgent.unavailable", field="currentDirectory")
    if switching_computer and not current_directory:
        if agent.home_filesystem_policy == "deny" or "filesystem.resolve" not in snapshot:
            return None, None
        await db.commit()
        home = await execution_home(db, agent, switching_computer=True)
        return (home, agent.home_filesystem_policy) if home is not None else (None, None)
    selected = current_directory or (agent.home_directory if unavailable else await execution_home(db, agent))
    if selected is None:
        return None, None
    try:
        selected = _absolute_path(selected)
    except ValueError as exc:
        raise SessionServiceError(400, "session.invalidWorkingDirectory", field="currentDirectory") from exc
    if unavailable:
        return selected, None
    if snapshot is None or "filesystem.resolve" not in snapshot:
        if defer_unavailable:
            return selected, None
        if switching_computer and snapshot is not None:
            raise SessionServiceError(409, "executionAgent.operationUnavailable", field="currentDirectory")
        raise SessionServiceError(409, "executionAgent.unavailable", field="currentDirectory")
    # Computer switches probe first, then recheck the binding under the lock.
    if switching_computer:
        await db.commit()
    try:
        result = await ExecutionClient(agent.id, snapshot).request(
            "filesystem.resolve", {"path": selected}, DirectoryResult
        )
    except ExecutionClientError as exc:
        if defer_unavailable:
            return selected, None
        if switching_computer and (exc.code.startswith("executionAgent.") or exc.code == "maintenance.busy"):
            raise SessionServiceError(409, exc.code, field="currentDirectory") from exc
        raise SessionServiceError(
            400, "session.invalidWorkingDirectory", field="currentDirectory"
        ) from exc
    assert isinstance(result, DirectoryResult)
    policy = execution_filesystem_policy(agent, result.path)
    if policy == "deny":
        raise SessionServiceError(403, "permission.denied", field="currentDirectory")
    return result.path, policy


def remember_computer_directory(
    directories: dict[str, str] | None, agent_id: UUID | None, directory: str | None,
) -> dict[str, str] | None:
    if agent_id is None:
        return directories
    updated = dict(directories or {})
    if directory is None:
        updated.pop(str(agent_id), None)
    else:
        updated[str(agent_id)] = directory
    return updated or None


async def computer_switch_binding(db: AsyncSession, user_id: UUID, target_id: UUID) -> tuple[int, int | None]:
    """Wake an owned switch target before probing paths or locking either row."""
    agent = await owned_computer(db, user_id, target_id)
    if agent is None:
        raise SessionServiceError(404, "executionAgent.notFound", field="preferredExecutionAgentId")
    if not await ensure_awake(db, agent) or execution_agent_connections.snapshot(agent.id) is None:
        raise SessionServiceError(409, "executionAgent.unavailable", field="currentDirectory")
    return agent.revision, execution_agent_connections.generation(agent.id)


async def resolve_computer_switch(
    db: AsyncSession, user_id: UUID, target_id: UUID, source_id: UUID | None,
    current_directory: str | None, coding_workspace: dict[str, Any] | None,
    *, remembered_directory: str | None = None,
) -> tuple[str | None, str | None, bool]:
    binding = coding_workspace or {}
    worktree_path = binding.get("path")
    if binding.get("mode") == "worktree" and is_absolute_path(worktree_path):
        if binding.get("executionAgentId") == str(target_id):
            current_directory = worktree_path
        elif (binding.get("executionAgentId") == str(source_id) and is_absolute_path(current_directory)
              and within(current_directory, worktree_path)):
            current_directory = None
    for candidate in dict.fromkeys((remembered_directory, current_directory)):
        if candidate is None:
            continue
        try:
            path, policy = await validate_execution_preferences(db, user_id, target_id, candidate, switching_computer=True)
            return path, policy, candidate == remembered_directory
        except SessionServiceError as exc:
            if exc.code not in {"session.invalidWorkingDirectory", "permission.denied", "executionAgent.operationUnavailable"}:
                raise
    path, policy = await validate_execution_preferences(db, user_id, target_id, None, switching_computer=True)
    return path, policy, False


async def workspace_context(db: AsyncSession, item: ChatSession) -> dict[str, Any]:
    agent_id = item.preferred_execution_agent_id
    context = {
        "executionAgentId": str(agent_id) if agent_id else None,
        "connected": False,
        "operations": [],
    }
    if agent_id is None:
        return context
    agent = await owned_computer(db, item.user_id, agent_id)
    snapshot = execution_agent_connections.snapshot(agent_id)
    if agent is None or snapshot is None:
        return context
    return {**context, "connected": True, "operations": sorted(snapshot)}


async def owned_session(
    db: AsyncSession,
    session_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
    include_deleted: bool = False,
) -> ChatSession | None:
    statement = select(ChatSession).where(
        ChatSession.id == session_id,
        ChatSession.user_id == user_id,
        ChatSession.session_type == "chat",
    )
    if not include_deleted:
        from mato_loop_backend.sessions.state import deleted_session_clause

        statement = statement.where(~deleted_session_clause())
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    session = await db.scalar(statement)
    if session is not None and session.project_id is not None:
        await require_group_permission(db, user_id, "projects")
    return session


async def get_owned_session(
    db: AsyncSession,
    session_id: UUID,
    user_id: UUID,
    *,
    for_update: bool = False,
) -> ChatSession | None:
    from mato_loop_backend.sessions.state import require_session_available

    item = await owned_session(
        db, session_id, user_id, for_update=for_update, include_deleted=True
    )
    if item is not None and item.parent_session_id is not None:
        raise SessionServiceError(403, "session.readOnly")
    if item is not None:
        await require_session_available(db, item)
    return item


def _silenced_run_clause(source, run_id):
    tool_message = aliased(Message, name="silence_message")
    # Keep the partial-index predicate static even in generic prepared plans.
    runtime = "silence_message.provider_data['_matoloop']"
    silenced = select(tool_message.id).where(
        tool_message.session_id == source.session_id,
        tool_message.role == literal_column("'tool'"),
        literal_column(f"{runtime} ->> 'runId'", String) == run_id,
        literal_column(f"{runtime} ->> 'toolName'", String) == literal_column("'silence'"),
        literal_column(f"CAST(({runtime} ->> 'suppressResponseNotification') AS BOOLEAN)").is_(True),
    ).correlate(source).exists()
    # Preserve the UUID index lookup even for legacy messages without a valid run ID.
    identity = AgentRun.id if source is AgentRun else case(
        {True: run_id.cast(Uuid)}, value=func.pg_input_is_valid(run_id, "uuid"),
    )
    mode = run_notification_mode(identity, source.session_id).correlate(source).scalar_subquery()
    return case({"errors_only": True, "always": False}, value=mode, else_=silenced)


def unread_response_clause():
    host = Message.provider_data["_matoloop"]
    silenced = _silenced_run_clause(Message, host["runId"].as_string())
    shell_update = (host["origin"].as_string() == "host") & host.has_key("shellJobResults")
    end_turn_only = (Message.content == "") & Message.tool_calls.contains([{"name": "end_turn"}])
    return and_(
        Message.role == "assistant",
        shell_update.is_not(True),
        or_(Message.error_code.is_not(None), and_(~silenced, end_turn_only.is_not(True))),
    )


def has_unread_messages(
    item: ChatSession, last_assistant_message_at: datetime | None
) -> bool:
    return bool(
        last_assistant_message_at
        and (item.last_read_at is None or last_assistant_message_at > item.last_read_at)
    )


async def session_detail_payload(
    db: AsyncSession,
    item: ChatSession,
    *,
    session_serializer: PayloadSerializer,
    message_serializer: MessageSerializer,
    context_summary_serializer: MessageSerializer,
    history_preview: bool = False,
    first_view: bool = False,
) -> dict[str, Any]:
    with request_phase("historyPage"):
        messages, context_summaries, next_message_cursor = await session_message_page(
            db,
            item.id,
            page_size=20,
            cursor=None,
            history_preview=history_preview,
            first_view=first_view,
        )
    with request_phase("historyAttributions"):
        attributions = await message_attributions(db, messages)
    with request_phase("sessionLatestRun"):
        latest_run = await _latest_root_run(db, item.id)
    active_run = latest_run if latest_run and latest_run.status in ACTIVE_RUN_STATUSES else None
    if active_run is None or active_run.status in {"waiting_approval", "waiting_input"}:
        active_run = await db.scalar(select(AgentRun).where(
            AgentRun.session_id == item.id, AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        ).order_by(AgentRun.status.in_(("running", "queued")).desc(),
                   AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1))
    voice = bool(active_run and active_run.input_message_id and await is_voice_run(db, item, active_run.id))
    retry_message_id = None
    if item.parent_session_id is None and active_run is None and messages:
        retry_source = await ChatHistoryService.retry_source(
            db,
            session_id=item.id,
            messages=messages,
            message_id=messages[-1].id,
        )
        if retry_source is not None:
            retry_message_id = messages[-1].id
        elif next_message_cursor is not None:
            target = messages[-1]
            if target.role == "assistant" and target.error_code and target.error_run_id:
                failed_run = await db.get(AgentRun, target.error_run_id)
                if failed_run and failed_run.session_id == item.id and failed_run.status == "failed":
                    input_row = (await db.execute(select(Message.created_at, Message.id).where(
                        Message.id == failed_run.input_message_id,
                        Message.session_id == item.id, Message.role == "user",
                    ))).one_or_none()
                    if input_row is not None:
                        # The retry action still revalidates the complete locked history.
                        run_id = Message.provider_data["_matoloop"]["runId"].as_string()
                        continuation = Message.provider_data["_matoloop"]["continuationRunId"].as_string()
                        conflict = await db.scalar(select(select(Message.id).where(
                            Message.session_id == item.id,
                            tuple_(Message.created_at, Message.id) > (input_row.created_at, input_row.id),
                            or_(
                                and_(run_id.is_not(None), run_id != str(failed_run.id)),
                                and_(Message.error_run_id.is_not(None), Message.error_run_id != failed_run.id),
                                and_(Message.role == "user", continuation.is_distinct_from(str(failed_run.id))),
                            ),
                        ).exists()))
                        if conflict is False:
                            retry_message_id = target.id
    if first_view:
        session = await session_serializer(db, item)
        metadata = {"firstView": True}
    else:
        session, metadata = await _session_detail_metadata(db, item, latest_run, session_serializer)
    with serialization_timing():
        return {
            **session,
            **metadata,
            "messages": [
                message_serializer(
                    message,
                    retry_available=message.id == retry_message_id,
                    attribution=attributions.get(message.id),
                    attribution_resolved=True,
                )
                for message in messages
            ],
            "latestRunId": str(latest_run.id) if latest_run else None,
            "contextSummaries": [context_summary_serializer(summary) for summary in context_summaries],
            "nextMessageCursor": next_message_cursor,
            "activeRun": (
                {
                    "id": str(active_run.id),
                    "status": active_run.status,
                    "voice": voice,
                    "modelName": active_run.model_name,
                    "agentProfileId": str(active_run.agent_profile_id) if active_run.agent_profile_id else None,
                    "createdAt": active_run.created_at.isoformat() if active_run.created_at else None,
                    **run_timing_payload(active_run),
                }
                if active_run else None
            ),
        }


async def _latest_root_run(db: AsyncSession, session_id: UUID) -> AgentRun | None:
    return await db.scalar(
        select(AgentRun)
        .where(
            AgentRun.session_id == session_id,
            AgentRun.parent_run_id.is_(None),
        )
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
    )


async def session_view_metadata(
    db: AsyncSession, item: ChatSession, serializer: PayloadSerializer,
) -> dict[str, Any]:
    with request_phase("sessionLatestRun"):
        latest_run = await _latest_root_run(db, item.id)
    session, metadata = await _session_detail_metadata(db, item, latest_run, serializer)
    return {"viewMetadata": True, **metadata, **session}


async def _session_detail_metadata(
    db: AsyncSession, item: ChatSession, latest_run: AgentRun | None, session_serializer: PayloadSerializer,
) -> tuple[dict[str, Any], dict[str, Any]]:
    latest_performance_provider_data = _model_context_query(item.id).scalar_subquery()
    unread = select(1).where(
        Message.session_id == item.id, unread_response_clause(),
    ).correlate(None)
    if item.last_read_at is not None:
        unread = unread.where(Message.created_at > item.last_read_at)
    with request_phase("sessionMessageMetrics"):
        (
            last_message_at,
            has_unread,
            user_request_count,
            latest_performance_data,
            last_user_message_at,
        ) = (
            await db.execute(
                select(
                    func.max(Message.created_at),
                    unread.exists(),
                    func.count(Message.id).filter(Message.role == "user"),
                    latest_performance_provider_data,
                    func.max(Message.created_at).filter(Message.role == "user"),
                ).where(Message.session_id == item.id, Message.role.in_(VISIBLE_MESSAGE_ROLES))
            )
        ).one()
    with request_phase("sessionTodoSnapshot"):
        todos = await _latest_session_todos(db, item.id, latest_run.id if latest_run else None)
    with request_phase("sessionViewState"):
        session = await session_serializer(
            db, item, last_message_at=last_message_at, has_unread_messages=bool(has_unread),
        )
    return session, {
        "lastUserMessageAt": last_user_message_at.isoformat() if last_user_message_at else None,
        "todos": todos,
        "userRequestCount": user_request_count,
        "latestModelContext": _latest_model_context(latest_performance_data),
    }


async def _latest_session_todos(db: AsyncSession, session_id: UUID, latest_run_id: UUID | None) -> list[dict[str, Any]]:
    runtime = Message.provider_data["_matoloop"]
    snapshots = await db.stream_scalars(
        select(Message)
        .options(load_only(Message.role, Message.content, Message.error_code, Message.provider_data, raiseload=True))
        .where(
            Message.session_id == session_id,
            Message.role == "tool",
            runtime["toolName"].as_string() == "todo_write",
            runtime["errorCode"].as_string().is_(None),
        ).order_by(Message.created_at.desc(), Message.id.desc())
        .execution_options(yield_per=20)
    )
    try:
        async for message in snapshots:
            snapshot = todo_snapshot(message, latest_run_id=latest_run_id)
            if snapshot is not None:
                return snapshot
    finally:
        await snapshots.close()
    return []


def _model_context_query(session_id: UUID, model: ModelConfig | None = None):
    message = aliased(Message)
    performance = message.provider_data["_matoloop"]["performance"]
    estimated = performance["estimatedInputTokens"]
    budget = performance["inputBudgetTokens"]
    usage = message.provider_data["usage"]
    usage_fields = (
        literal("usage").cast(String), func.jsonb_build_object(
            literal("input_tokens").cast(String), usage["input_tokens"],
            literal("cached_input_tokens").cast(String), usage["cached_input_tokens"],
        ),
    ) if model is not None else ()
    statement = select(func.jsonb_build_object(literal("_matoloop").cast(String), func.jsonb_build_object(
        literal("modelName").cast(String), message.model_name,
        literal("performance").cast(String), func.jsonb_build_object(
            literal("estimatedInputTokens").cast(String), estimated,
            literal("inputBudgetTokens").cast(String), budget,
            literal("breakdown").cast(String), performance["breakdown"],
        ),
    ), *usage_fields).cast(JSONB)).where(
        message.session_id == session_id,
        message.role == "assistant",
        func.jsonb_typeof(estimated) == "number",
        func.jsonb_typeof(budget) == "number",
        estimated.as_string().op("~")(r"^[0-9]+$"),
        budget.as_string().op("~")(r"^[1-9][0-9]*$"),
    )
    if model is not None:
        statement = statement.where(
            performance["modelId"].as_string() == model.model_id,
            performance["providerId"].as_string() == str(model.provider_id),
        )
    return statement.order_by(message.created_at.desc(), message.id.desc()).limit(1)


async def session_metric_model(db: AsyncSession, session_id: UUID, ai: AiSettings, model_id: UUID) -> ModelConfig | None:
    model = next((item for item in ai.models if item.id == model_id), None)
    owner = provider_for_session(ai, model)
    if owner is None or owner.adapter_type != "adaptive":
        return model
    route = Message.provider_data["_matoloop"]["adaptive"]
    target_id = await db.scalar(select(route["targetId"].as_string()).where(
        Message.session_id == session_id, Message.role == "user",
        route["virtualId"].as_string() == str(model_id),
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
    return next((item for item in ai.models if str(item.id) == target_id), None)


async def session_model_context(db: AsyncSession, session_id: UUID, model: ModelConfig) -> ModelContext | None:
    return _latest_model_context(await db.scalar(_model_context_query(session_id, model)))


def _message_section_start() -> Any:
    # Keep in sync with the transcript's assistant section boundaries.
    return or_(
        Message.role != "assistant",
        Message.provider_data["_matoloop"]["source"]["type"].as_string() == "automationRun",
    )


def _message_window_anchors(session_id: UUID) -> Any:
    return select(
        Message.created_at, Message.id,
        (func.octet_length(Message.content)
         + func.least(func.coalesce(func.octet_length(Message.tool_calls.cast(String)), 0), 4_000)
         + func.coalesce(func.octet_length(Message.public_reasoning.cast(String)), 0)
         + 2_000).label("payload_bytes"),
    ).where(Message.session_id == session_id, Message.role != "tool")


def _tool_result_carrier(lower_bound: tuple[datetime, UUID] | None = None) -> Any:
    carrier = aliased(Message)
    carrier_run = carrier.provider_data["_matoloop"]["runId"].as_string()
    result_run = Message.provider_data["_matoloop"]["runId"].as_string()
    # Reused legacy call IDs belong to the nearest compatible carrier.
    statement = select(carrier.id).where(
        carrier.session_id == Message.session_id,
        carrier.role == "assistant",
        carrier.tool_calls.contains(func.jsonb_build_array(
            func.jsonb_build_object("id", Message.tool_call_id),
        )),
        tuple_(carrier.created_at, carrier.id) < tuple_(Message.created_at, Message.id),
        or_(carrier_run.is_(None), result_run.is_(None), carrier_run == result_run),
    )
    if lower_bound is not None:
        # Older carriers cannot win over an in-window carrier, and would not be returned anyway.
        statement = statement.where(tuple_(carrier.created_at, carrier.id) >= lower_bound)
    return statement.order_by(carrier.created_at.desc(), carrier.id.desc()).limit(1).correlate(Message).scalar_subquery()


async def session_message_page(
    db: AsyncSession,
    session_id: UUID,
    *,
    page_size: int,
    cursor: UUID | None,
    history_preview: bool = False,
    newer: bool = False,
    first_view: bool = False,
) -> tuple[list[Message], list[ContextSummary], str | None]:
    cursor_order: tuple[datetime, UUID] | None = None
    if cursor is not None:
        with request_phase("historyCursor"):
            cursor_row = (
                await db.execute(
                    select(Message.created_at, Message.id).where(
                        Message.id == cursor,
                        Message.session_id == session_id,
                        Message.role != "tool",
                    )
                )
            ).one_or_none()
        if cursor_row is None:
            raise SessionServiceError(400, "validation.invalid", field="cursor")
        cursor_order = (cursor_row.created_at, cursor_row.id)

    # Keep each tool-call carrier with its results, including on cursor pages.
    anchors_statement = _message_window_anchors(session_id)
    preview = history_preview and cursor_order is None and not newer
    if preview:
        # The UI folds consecutive assistants together. A preceding user (or
        # standalone automation reply) starts a new section and gives it a stable key.
        anchors_statement = anchors_statement.add_columns(_message_section_start().label("section_start"))
    elif cursor_order is not None:
        order = tuple_(Message.created_at, Message.id)
        anchors_statement = anchors_statement.where(order > cursor_order if newer else order < cursor_order)
    sort_order = (Message.created_at, Message.id) if newer else (Message.created_at.desc(), Message.id.desc())
    carrier_limit = _HISTORY_PREVIEW_CARRIERS if preview else page_size
    section_limit = _HISTORY_PREVIEW_SECTIONS
    byte_budget = _MESSAGE_PAGE_BYTES
    if preview and first_view:
        carrier_limit, section_limit, byte_budget = _FIRST_VIEW_CARRIERS, _FIRST_VIEW_SECTIONS, _FIRST_VIEW_BYTES
    with request_phase("historyAnchors"):
        anchors = (
            await db.execute(
                anchors_statement.order_by(*sort_order).limit(carrier_limit + 1)
            )
        ).all()
    # This is an approximate visible-message budget, not a response-size cap.
    # A carrier and its parallel results remain atomic; tool bodies/arguments are lazy.
    count = size = sections = last_boundary = 0
    for anchor in anchors[:carrier_limit]:
        size += getattr(anchor, "payload_bytes", 0)
        if count and size > byte_budget:
            break
        count += 1
        if preview and anchor.section_start:
            sections += 1
            last_boundary = count
            # Only the existing preview keeps short sessions whole by default.
            if sections >= section_limit and (first_view or len(anchors) > page_size):
                break
    if preview and last_boundary and count < len(anchors):
        # If the budget cuts an older section in half, leave that section for
        # the cursor page rather than changing its group when history is loaded.
        count = last_boundary
    page_anchors = anchors[:count]
    if not page_anchors:
        # Legacy tool-only histories have no carrier to render safely.
        return [], [], None

    last = page_anchors[-1]
    more = len(anchors) > count
    oldest = page_anchors[0] if newer else last
    lower_bound = (oldest.created_at, oldest.id)
    if newer:
        upper_bound = (anchors[count].created_at, anchors[count].id) if more else None
    else:
        upper_bound = cursor_order
    messages, context_summaries = await _load_message_window(
        db, session_id, [anchor.id for anchor in page_anchors], lower_bound, upper_bound,
    )
    next_cursor = str(last.id) if more else None
    return messages, context_summaries, next_cursor


async def session_message_window(
    db: AsyncSession, session_id: UUID, message_id: UUID,
) -> tuple[list[Message], list[ContextSummary], str | None, str | None] | None:
    """Load the section containing message_id without hydrating newer history.

    A window whose complete section exceeds the budget falls back to paging.
    The caller must not append this window to an unrelated latest preview.
    """
    with request_phase("historyCursor"):
        target = (await db.execute(select(
            Message.id, Message.role, case((Message.role == "tool", _tool_result_carrier())).label("carrier_id"),
        ).where(Message.session_id == session_id, Message.id == message_id))).one_or_none()
    anchor_id = target and (target.carrier_id if target.role == "tool" else target.id)
    if anchor_id is None:
        raise SessionServiceError(404, "session.messageNotFound")
    order = tuple_(Message.created_at, Message.id)
    target_order = select(Message.created_at, Message.id).where(
        Message.session_id == session_id, Message.id == anchor_id,
    ).scalar_subquery()
    rows = _message_window_anchors(session_id).add_columns(_message_section_start().label("section_start"))
    with request_phase("historyAnchors"):
        older = (await db.execute(rows.where(order <= target_order).order_by(
            Message.created_at.desc(), Message.id.desc(),
        ).limit(_HISTORY_PREVIEW_CARRIERS + 1))).all()
    if not older:
        raise SessionServiceError(404, "session.messageNotFound")
    start = next((index for index, row in enumerate(older) if row.section_start), len(older) - 1)
    selected = list(older[:start + 1])
    remaining = _HISTORY_PREVIEW_CARRIERS - len(selected)
    if remaining < 0:
        return None
    with request_phase("historyAnchors"):
        newer = (await db.execute(rows.where(order > target_order).order_by(
            Message.created_at, Message.id,
        ).limit(remaining + 1))).all()
    end = next((index for index, row in enumerate(newer) if row.section_start), len(newer))
    if end > remaining:
        return None
    selected.extend(newer[:end])
    if len(selected) > 1 and sum(row.payload_bytes for row in selected) > _MESSAGE_PAGE_BYTES:
        return None
    lower_bound = (older[start].created_at, older[start].id)
    upper_bound = (newer[end].created_at, newer[end].id) if end < len(newer) else None
    messages, summaries = await _load_message_window(
        db, session_id, [row.id for row in selected], lower_bound, upper_bound,
    )
    return (
        messages, summaries,
        str(lower_bound[1]) if start + 1 < len(older) else None,
        str((newer[end - 1] if end else older[0]).id) if upper_bound is not None else None,
    )


async def _load_message_window(
    db: AsyncSession, session_id: UUID, anchor_ids: list[UUID],
    lower_bound: tuple[datetime, UUID], upper_bound: tuple[datetime, UUID] | None,
) -> tuple[list[Message], list[ContextSummary]]:
    anchors = and_(Message.role != "tool", Message.id.in_(anchor_ids))
    messages_statement = select(Message).where(Message.session_id == session_id)
    if upper_bound is None:
        # At the live tail the range is already bounded by the oldest anchor.
        # Fetch results with their carriers and batch all attachments in one pass.
        messages_statement = messages_statement.where(
            tuple_(Message.created_at, Message.id) >= lower_bound,
            or_(anchors, and_(Message.role == "tool", Message.tool_call_id.is_not(None),
                              _tool_result_carrier(lower_bound).in_(anchor_ids))),
        )
    else:
        # Historical results may arrive outside the window. Narrow by call IDs
        # first rather than scanning the entire remaining history.
        messages_statement = messages_statement.where(anchors)
    with request_phase("historyMessages"):
        messages = list(
            (
                await db.scalars(
                    messages_statement.options(selectinload(Message.attachments)).order_by(
                        Message.created_at, Message.id
                    )
                )
            ).all()
        )
    carriers = sum(message.role != "tool" for message in messages)
    request_counter("historyMessageCount", carriers)
    call_ids = {
        call["id"] for message in messages if upper_bound is not None and message.role == "assistant"
        for call in (message.tool_calls or [])
        if isinstance(call, dict) and isinstance(call.get("id"), str)
    }
    if call_ids:
        with request_phase("historyToolResults"):
            results = (await db.scalars(select(Message).where(
                Message.session_id == session_id,
                Message.role == "tool",
                Message.tool_call_id.in_(call_ids),
                # Results must follow their carrier, but may be later than the page's upper bound.
                tuple_(Message.created_at, Message.id) > lower_bound,
                _tool_result_carrier(lower_bound).in_([message.id for message in messages if message.role == "assistant"]),
            ).options(selectinload(Message.attachments)))).all()
        messages.extend(results)
        messages.sort(key=lambda message: (message.created_at, message.id))
    request_counter("historyToolResultCount", len(messages) - carriers)
    summaries_statement = select(ContextSummary).where(
        ContextSummary.session_id == session_id,
        tuple_(ContextSummary.created_at, ContextSummary.id) >= lower_bound,
    )
    if upper_bound is not None:
        summaries_statement = summaries_statement.where(
            tuple_(ContextSummary.created_at, ContextSummary.id) < upper_bound
        )
    with request_phase("historyContextSummaries"):
        context_summaries = list(
            (
                await db.scalars(
                    summaries_statement.order_by(
                        ContextSummary.created_at, ContextSummary.id
                    )
                )
            ).all()
        )
    return messages, context_summaries


async def message_attributions(
    db: AsyncSession, messages: list[Message]
) -> dict[UUID, tuple[UUID, UUID | None]]:
    assistants = [message for message in messages if message.role == "assistant"]
    if not assistants:
        return {}
    stamped_messages: set[UUID] = set()
    stamped_run_ids: dict[UUID, UUID] = {}
    stamped_profile_ids: dict[UUID, UUID | None] = {}
    invalid_stamps: set[UUID] = set()
    for message in assistants:
        metadata = (message.provider_data or {}).get("_matoloop", {})
        if not isinstance(metadata, dict) or not (
            "runId" in metadata or "agentProfileId" in metadata
        ):
            continue
        stamped_messages.add(message.id)
        if "runId" not in metadata or "agentProfileId" not in metadata:
            invalid_stamps.add(message.id)
            continue
        try:
            stamped_run_id = UUID(metadata["runId"])
            stamped_profile_id = (
                UUID(metadata["agentProfileId"])
                if metadata.get("agentProfileId") is not None
                else None
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            invalid_stamps.add(message.id)
            continue
        stamped_run_ids[message.id] = stamped_run_id
        stamped_profile_ids[message.id] = stamped_profile_id
    message_ids = {message.id for message in assistants}
    sessions_by_message = {message.id: message.session_id for message in assistants}
    session_ids = set(sessions_by_message.values())
    candidates: dict[UUID, set[UUID]] = {message.id: set() for message in assistants}
    error_run_ids = {
        message.error_run_id for message in assistants if message.error_run_id is not None
    }
    runs = list((await db.execute(select(
        AgentRun.id,
        AgentRun.agent_profile_id,
        AgentRun.result_message_id,
        AgentRun.session_id,
        Message.provider_data.label("input_provider_data"),
    ).outerjoin(Message, Message.id == AgentRun.input_message_id).where(
        or_(
            AgentRun.result_message_id.in_(message_ids),
            AgentRun.id.in_(error_run_ids | set(stamped_run_ids.values())),
        ),
        AgentRun.session_id.in_(session_ids),
    ))).all())
    run_sessions = {row.id: row.session_id for row in runs}
    profiles = {row.id: row.agent_profile_id for row in runs}
    historical_profiles = {
        row.id: ((getattr(row, "input_provider_data", None) or {}).get("_matoloop", {})
                 .get("agentProfileIdsByRun", {}).get(str(row.id), []))
        for row in runs
    }
    for message in assistants:
        if (
            message.id not in stamped_messages
            and message.error_run_id is not None
            and run_sessions.get(message.error_run_id) == message.session_id
        ):
            candidates[message.id].add(message.error_run_id)
    for row in runs:
        if (
            row.result_message_id in candidates
            and row.result_message_id not in stamped_messages
            and row.session_id == sessions_by_message[row.result_message_id]
        ):
            candidates[row.result_message_id].add(row.id)

    automation_rows = list((await db.execute(
        select(
            AutomationRun.output_message_id,
            AgentRun.id,
            AgentRun.agent_profile_id,
            AgentRun.session_id,
        )
        .join(AgentRun, AgentRun.id == AutomationRun.agent_run_id)
        .where(
            AutomationRun.output_message_id.in_(message_ids),
        )
    )).all())
    automation_links: dict[UUID, set[UUID]] = {}
    for row in automation_rows:
        automation_links.setdefault(row.output_message_id, set()).add(row.id)
        if row.output_message_id not in stamped_messages:
            candidates[row.output_message_id].add(row.id)
        profiles[row.id] = row.agent_profile_id
        run_sessions[row.id] = row.session_id

    resolved = {}
    for message_id, run_id in stamped_run_ids.items():
        automation_run_ids = automation_links.get(message_id)
        valid_run = (
            automation_run_ids == {run_id}
            if automation_run_ids
            else run_sessions.get(run_id) == sessions_by_message[message_id]
        )
        stamped_profile = stamped_profile_ids[message_id]
        if valid_run and (profiles.get(run_id) == stamped_profile
                          or str(stamped_profile) in historical_profiles.get(run_id, [])):
            resolved[message_id] = (run_id, stamped_profile)
        else:
            invalid_stamps.add(message_id)

    calls_by_message = {
        message.id: {
            str(call["id"])
            for call in message.tool_calls or []
            if isinstance(call, dict) and call.get("id")
        }
        for message in assistants
        if message.id not in stamped_messages
    }
    tool_call_ids = set().union(*calls_by_message.values())
    if tool_call_ids:
        tool_rows = list((await db.execute(
            select(Message.session_id, Message.tool_call_id, Message.provider_data).where(
                Message.role == "tool",
                Message.session_id.in_({message.session_id for message in assistants}),
                Message.tool_call_id.in_(tool_call_ids),
            )
        )).all())
        tool_runs: dict[tuple[UUID, str], set[UUID]] = {}
        for row in tool_rows:
            raw_run_id = (row.provider_data or {}).get("_matoloop", {}).get("runId")
            try:
                linked_run_id = UUID(raw_run_id) if isinstance(raw_run_id, str) else None
            except ValueError:
                linked_run_id = None
            if linked_run_id is not None and row.tool_call_id is not None:
                tool_runs.setdefault((row.session_id, row.tool_call_id), set()).add(linked_run_id)
        linked_run_ids = set().union(*tool_runs.values()) if tool_runs else set()
        if linked_run_ids:
            profile_rows = list((await db.execute(
                select(AgentRun.id, AgentRun.agent_profile_id, AgentRun.session_id).where(
                    AgentRun.id.in_(linked_run_ids),
                    AgentRun.session_id.in_(session_ids),
                )
            )).all())
            profiles.update({row.id: row.agent_profile_id for row in profile_rows})
            run_sessions.update({row.id: row.session_id for row in profile_rows})
        for message in assistants:
            if message.id in stamped_messages:
                continue
            for call_id in calls_by_message[message.id]:
                candidates[message.id].update(
                    run_id
                    for run_id in tool_runs.get((message.session_id, call_id), ())
                    if run_sessions.get(run_id) == message.session_id
                )

    resolved.update({
        message_id: (run_id, profiles.get(run_id))
        for message_id, run_ids in candidates.items()
        if message_id not in invalid_stamps and len(run_ids) == 1
        for run_id in run_ids
    })
    return resolved


async def latest_user_message(db: AsyncSession, session_id: UUID) -> Message:
    message = await db.scalar(
        select(Message)
        .where(Message.session_id == session_id, Message.role == "user")
        .options(selectinload(Message.attachments))
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    )
    if message is None:
        raise RuntimeError("Persisted user message is missing after agent start")
    return message


async def find_message_submission(
    db: AsyncSession, user_id: UUID, request_id: UUID,
) -> tuple[UUID, UUID] | None:
    from mato_loop_backend.sessions.state import deleted_session_clause

    row = (await db.execute(
        select(AgentRun.session_id, Message.id)
        .join(ChatSession, ChatSession.id == AgentRun.session_id)
        .join(Message, (Message.id == AgentRun.input_message_id) & (Message.session_id == ChatSession.id))
        .where(
            AgentRun.id == request_id,
            AgentRun.parent_run_id.is_(None),
            ChatSession.parent_session_id.is_(None),
            ChatSession.user_id == user_id,
            project_session_clause(),
            ChatSession.session_type == "chat",
            ~deleted_session_clause(),
            Message.role == "user",
        )
    )).one_or_none()
    return (row[0], row[1]) if row is not None else None


async def duplicate_submission_response(
    db: AsyncSession,
    run_id: UUID | None,
    user_id: UUID,
    *,
    requested_session_id: UUID | None = None,
    session_serializer: PayloadSerializer,
    message_serializer: MessageSerializer,
) -> dict[str, Any] | None:
    if run_id is None:
        return None
    run = await db.scalar(
        select(AgentRun)
        .join(ChatSession, ChatSession.id == AgentRun.session_id)
        .where(
            AgentRun.id == run_id,
            AgentRun.parent_run_id.is_(None),
            ChatSession.user_id == user_id,
            ChatSession.session_type == "chat",
        )
    )
    if run is None:
        return None
    item = await get_owned_session(db, run.session_id, user_id)
    if requested_session_id is not None and run.session_id != requested_session_id:
        raise SessionServiceError(409, "http.conflict")
    message = await db.scalar(
        select(Message)
        .where(
            Message.id == run.input_message_id,
            Message.session_id == run.session_id,
            Message.role == "user",
        )
        .options(selectinload(Message.attachments))
    )
    if item is None or message is None:
        raise RuntimeError("Persisted agent run input is missing")
    if run.status == "queued":
        AgentRuntime._schedule_run(run)
    response = {
        "runId": str(run.id),
        "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
        "modelName": run.model_name,
        **run_timing_payload(run),
        "message": message_serializer(message),
    }
    if requested_session_id is not None:
        return {**response, "sessionTrustLevel": item.trust_level}
    return {
        "session": await session_serializer(db, item, last_message_at=message.created_at),
        **response,
    }


def _encode_session_cursor(
    user_id: UUID,
    scope: str,
    priority: bool,
    activity_at: datetime,
    session_id: UUID,
) -> str:
    value = json.dumps(
        [str(user_id), scope, priority, activity_at.isoformat(), str(session_id)],
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _decode_session_cursor(
    value: str, user_id: UUID, scope: str
) -> tuple[bool, datetime, UUID]:
    try:
        decoded = base64.b64decode(
            value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
        )
        payload = json.loads(decoded)
        if not (
            isinstance(payload, list)
            and len(payload) == 5
            and all(
                isinstance(item, str)
                for item in (payload[0], payload[1], payload[3], payload[4])
            )
            and payload[1] == scope
            and type(payload[2]) is bool
            and UUID(payload[0]) == user_id
        ):
            raise ValueError
        activity_at = datetime.fromisoformat(payload[3])
        if activity_at.tzinfo is None:
            raise ValueError
        return payload[2], activity_at, UUID(payload[4])
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise SessionServiceError(400, "validation.invalid", field="cursor") from exc


def _session_status_payload(
    item: ChatSession, *, archived: bool, last_message_at: datetime | None, has_unread: bool,
) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "projectId": str(item.project_id) if item.project_id else None,
        "parentSessionId": None,
        "readOnly": False,
        "archived": archived,
        "archivedAt": item.archived_at.isoformat() if item.archived_at else None,
        "title": item.title,
        "titleGenerationStatus": item.title_generation_status,
        "pinned": bool(item.is_pinned),
        "createdAt": item.created_at.isoformat() if item.created_at else None,
        "updatedAt": item.updated_at.isoformat() if item.updated_at else None,
        "lastMessageAt": last_message_at.isoformat() if last_message_at else None,
        "hasUnreadMessages": has_unread,
    }


# Seek the newest matching row in the session/creation index instead of
# aggregating every message before the session page can be selected.
def _latest_message_at(condition):
    return (
        select(Message.created_at)
        .where(Message.session_id == ChatSession.id, condition)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
        .correlate(ChatSession)
        .scalar_subquery()
    )



def recent_activity(user_id: UUID):
    silent_automation_input = select(AgentRun.id).where(
        AgentRun.input_message_id == Message.id,
        AgentRun.session_id == Message.session_id,
        AgentRun.automation_origin.is_(True),
        AgentRun.status == "completed",
        AgentRun.notice_id.is_(None),
        _silenced_run_clause(AgentRun, AgentRun.id.cast(String)),
    ).correlate(Message).exists()
    activity_at = func.coalesce(
        _latest_message_at(and_(Message.role == "user", ~silent_automation_input)),
        ChatSession.created_at,
    )
    legacy_response = aliased(Message)
    legacy_response_id = (
        select(legacy_response.id)
        .where(
            legacy_response.session_id == AgentRun.session_id,
            legacy_response.role == "assistant",
            legacy_response.created_at >= AgentRun.created_at,
            legacy_response.created_at <= AgentRun.completed_at,
            legacy_response.generation_status == "completed",
            or_(legacy_response.tool_calls.is_(None), legacy_response.tool_calls == JSON.NULL, legacy_response.tool_calls == []),
            legacy_response.provider_data["_matoloop"]["runId"].as_string().is_(None),
            legacy_response.provider_data["_matoloop"]["continuationSegment"].as_boolean().is_not(True),
        )
        .order_by(legacy_response.created_at.desc(), legacy_response.id.desc())
        .limit(1)
        .correlate(AgentRun)
        .scalar_subquery()
    )
    last_response_at = (
        select(AgentRun.completed_at)
        .join(Message, Message.id == func.coalesce(AgentRun.result_message_id, legacy_response_id))
        .where(
            AgentRun.session_id == ChatSession.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(("completed", "failed", "cancelled")),
            AgentRun.completed_at.is_not(None),
            unread_response_clause(),
        )
        .order_by(AgentRun.completed_at.desc())
        .limit(1)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    last_question_at = (
        select(func.max(QuestionRequest.created_at))
        .where(QuestionRequest.session_id == ChatSession.id)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    last_approval_at = (
        select(func.max(ApprovalRequest.created_at))
        .where(ApprovalRequest.session_id == ChatSession.id, ApprovalRequest.user_id == user_id)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    return func.greatest(activity_at, last_response_at, last_question_at, last_approval_at)


async def list_sessions(
    db: AsyncSession,
    user_id: UUID,
    *,
    page_size: int,
    cursor: str | None,
    project_id: UUID | None,
    standalone: bool,
    session_serializer_factory: Callable[
        [AsyncSession, list[ChatSession]], Awaitable[PayloadSerializer]
    ] | None = None,
    archived: bool = False,
    include_archived: bool = False,
    sort: Literal["pinned", "recent"] = "pinned",
    session_ids: list[UUID] | None = None,
    home_session_ids: list[UUID] | None = None,
    status_only: bool = False,
) -> dict[str, Any]:
    if project_id is not None and standalone:
        raise SessionServiceError(400, "validation.invalid", field="projectId")
    if project_id is not None:
        await require_group_permission(db, user_id, "projects")
        owned_project = await db.scalar(
            select(Project.id).where(
                Project.id == project_id, Project.user_id == user_id, Project.delete_at.is_(None)
            )
        )
        if owned_project is None:
            raise SessionServiceError(404, "project.notFound", field="projectId")
    scope = str(project_id) if project_id is not None else "standalone" if standalone else "all"
    if archived or include_archived:
        scope += ":archived" if archived else ":including-archived"
    scope += f":{sort}:" + ("relevant-activity" if sort == "recent" else "user-message")
    if session_ids is not None:
        scope += ":ids:" + ",".join(sorted({str(item) for item in session_ids}))
    active_run_status = (
        select(AgentRun.status)
        .where(
            AgentRun.session_id == ChatSession.id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
        .limit(1)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    # All lists select roots, so checking the session and its project covers the entire ancestry.
    session_filters = [
        ChatSession.user_id == user_id,
        ChatSession.session_type == "chat",
        ChatSession.parent_session_id.is_(None),
        ChatSession.delete_at.is_(None),
        Project.delete_at.is_(None),
    ]
    status_archived = or_(ChatSession.archived_at.is_not(None), Project.archived_at.is_not(None))
    home = home_session_ids is not None
    if session_ids is not None:
        session_filters.append(ChatSession.id.in_(session_ids))
    else:
        session_filters.append(~select(SettingRecord.id).where(
            SettingRecord.user_id == user_id,
            SettingRecord.key == "assistant",
            SettingRecord.data["session_id"].astext == ChatSession.id.cast(String),
        ).correlate(ChatSession).exists())
    if project_id is not None:
        session_filters.append(ChatSession.project_id == project_id)
    elif standalone:
        session_filters.append(ChatSession.project_id.is_(None))
    else:
        session_filters.append(project_session_clause())
    if not include_archived:
        session_filters.append(status_archived if archived else ~status_archived)
        if archived and project_id is None:
            session_filters.append(Project.archived_at.is_(None))
    statement = select(ChatSession).outerjoin(Project, Project.id == ChatSession.project_id).where(*session_filters)
    last_message_at = _latest_message_at(Message.role.in_(VISIBLE_MESSAGE_ROLES))
    response_filter = unread_response_clause()
    if home:
        # Bound the session/creation index scan by the non-null read marker.
        response_filter = and_(response_filter, Message.created_at > ChatSession.last_read_at)
    last_assistant_message_at = _latest_message_at(response_filter)
    last_user_message_at = _latest_message_at(Message.role == "user")
    activity_at = func.coalesce(last_user_message_at, ChatSession.created_at)
    if sort == "recent":
        activity_at = recent_activity(user_id)
    priority = ChatSession.is_pinned
    if home:
        pending_approval = select(ApprovalRequest.id).where(
            ApprovalRequest.session_id == ChatSession.id,
            ApprovalRequest.user_id == user_id,
            ApprovalRequest.status == "pending",
            ApprovalRequest.action_kind != "terminal_command",
        ).correlate(ChatSession).exists()
        pending_question = select(QuestionRequest.id).where(
            QuestionRequest.session_id == ChatSession.id,
            QuestionRequest.status == "pending",
        ).correlate(ChatSession).exists()
        # Rank narrow rows once. Fetch session data and display-only dates only for selected IDs.
        activity = statement.with_only_columns(
            ChatSession.id, activity_at.label("activity_at"), status_archived.label("archived"),
            last_assistant_message_at.label("unread_at"), active_run_status.label("active_run_status"),
            or_(pending_approval, pending_question).label("pending"),
        ).subquery()
        candidates = select(
            activity,
            func.row_number().over(order_by=(activity.c.activity_at.desc(), activity.c.id.desc())).label("home_rank"),
        ).cte("home_sessions")
        ranked = candidates.c
        statement = select(ChatSession).join(candidates, ranked.id == ChatSession.id).where(or_(
            ranked.home_rank <= page_size, ranked.pending, ranked.active_run_status.is_not(None),
            ranked.unread_at.is_not(None), ranked.id.in_(home_session_ids),
        )).order_by(ranked.home_rank)
        last_assistant_message_at, active_run_status = ranked.unread_at, ranked.active_run_status
        activity_at, status_archived = ranked.activity_at, ranked.archived
    statement = statement.add_columns(
        last_message_at.label("last_message_at"), last_assistant_message_at.label("last_assistant_message_at"),
        active_run_status.label("active_run_status"), activity_at.label("activity_at"),
        last_user_message_at.label("last_user_message_at"),
    )
    if status_only:
        # Home's move dialog checks unsaved files and worktree changes before switching projects.
        workspace = (
            ChatSession.preferred_execution_agent_id, ChatSession.current_directory, ChatSession.workspace_mode,
        ) if home else ()
        statement = statement.options(load_only(
            ChatSession.id, ChatSession.project_id, ChatSession.archived_at, ChatSession.title,
            ChatSession.title_generation_status, ChatSession.is_pinned, ChatSession.created_at,
            ChatSession.updated_at, ChatSession.last_read_at, *workspace, raiseload=True,
        )).add_columns(status_archived.label("archived"))
    if not home and cursor is not None:
        cursor_priority, cursor_activity_at, cursor_id = _decode_session_cursor(
            cursor, user_id, scope
        )
        activity_tail = or_(
            activity_at < cursor_activity_at,
            and_(activity_at == cursor_activity_at, ChatSession.id < cursor_id),
        )
        if sort == "pinned":
            activity_tail = (
                or_(priority.is_(False), and_(priority.is_(True), activity_tail))
                if cursor_priority
                else and_(priority.is_(False), activity_tail)
            )
        statement = statement.where(activity_tail)
    if home:
        with request_phase("homeRanking"):
            rows = (await db.execute(statement)).all()
        request_counter("homeSessionCount", len(rows))
        request_counter("homeRetainedCount", len(home_session_ids))
    else:
        if sort == "pinned":
            statement = statement.order_by(priority.desc())
        statement = statement.order_by(activity_at.desc(), ChatSession.id.desc()).limit(page_size + 1)
        rows = (await db.execute(statement)).all()
    page = rows if home else rows[:page_size]
    if not page:
        return {"items": [], "nextCursor": None}
    session_serializer = None
    if not status_only:
        if session_serializer_factory is None:
            raise ValueError("Full session lists require a serializer factory")
        session_serializer = await session_serializer_factory(db, [row[0] for row in page])
    items = []
    for row in page:
        item, last_message_at, last_assistant_message_at, active_status, activity_at, last_user_message_at = row[:6]
        has_unread = has_unread_messages(item, last_assistant_message_at)
        if session_serializer is None:
            payload = _session_status_payload(
                item, archived=row[6], last_message_at=last_message_at, has_unread=has_unread,
            )
            if home:
                agent_id = item.preferred_execution_agent_id
                payload.update(
                    preferredExecutionAgentId=str(agent_id) if agent_id else None,
                    currentDirectory=item.current_directory, workspaceMode=item.workspace_mode or "local",
                )
        else:
            payload = await session_serializer(
                db, item, last_message_at=last_message_at, has_unread_messages=has_unread,
            )
        items.append({
            **payload,
            "activeRunStatus": active_status,
            **({"activityAt": activity_at.isoformat()} if sort == "recent" else {}),
            "lastUserMessageAt": last_user_message_at.isoformat() if last_user_message_at else None,
        })
    next_cursor = None
    if not home and len(rows) > page_size:
        item, _, _, _, activity_at, _ = page[-1][:6]
        next_cursor = _encode_session_cursor(
            user_id, scope,
            bool(item.is_pinned) if sort == "pinned" else False,
            activity_at, item.id,
        )
    return {"items": items, "nextCursor": next_cursor}


async def prepare_new_session(
    db: AsyncSession,
    user_id: UUID,
    payload,
    project: Project | None,
    *,
    command=None,
    creation_id: UUID | None = None,
    title: str | None = None,
    start_implementation: bool = False,
    handoff_private: bool = False,
    lock_profile: bool = False,
) -> tuple[ChatSession, AiSettings, str | None]:
    from mato_loop_backend.providers.settings_service import retired_model
    from mato_loop_backend.sessions.commands import command_profile_id
    from mato_loop_backend.sessions.templates import (
        load_template,
        validate_chat_model,
        validate_session_profile,
        without_retired_agent_models,
    )
    from mato_loop_backend.settings.session_profiles import ChatModelOverride

    template = await load_template(db, user_id, payload.session_template_id or (project.default_session_template_id if project else None))
    configuration = payload.session_profile or template.snapshot()
    # Initial client notes cannot self-declare public classification or a host revision.
    configuration.context_state = configuration.context_state.model_copy(update={"trust_level": "private", "revision": 0})
    configuration.model_reselection_agent_ids = []
    configuration.template_id = template.id
    configuration.worktrees_enabled = template.worktrees_enabled
    agent_profile_id = command_profile_id(command, payload.agent_profile_id or template.start_agent_id)
    if start_implementation:
        try:
            start_profile = await load_agent_profile(db, user_id, agent_profile_id)
        except AgentProfileUnavailable as exc:
            raise SessionServiceError(422, "agentProfile.selectedUnavailable") from exc
        if (start_profile.base_profile_id or start_profile.id) == PLAN_PROFILE_ID:
            agent_profile_id = BUILD_PROFILE_ID
    if configuration.agent_ids is not None and agent_profile_id not in configuration.agent_ids:
        raise SessionServiceError(422, "agentProfile.selectedUnavailable")
    fields = payload.model_fields_set
    configured_model = payload.model_id if "model_id" in fields else template.model_id
    configured_reasoning = payload.reasoning_effort if "reasoning_effort" in fields else template.reasoning_effort
    ai = await validate_session_profile(db, user_id, configuration, model_id=configured_model, defer_unavailable=True)
    if configured_model is not None and retired_model(ai, configured_model):
        configured_model = configured_reasoning = None
    configuration = without_retired_agent_models(ai, configuration)
    validate_chat_model(ai, ChatModelOverride(model_id=configured_model, reasoning_effort=configured_reasoning), defer_unavailable=True)
    await validate_agent_profile(db, user_id, agent_profile_id, for_update=lock_profile)
    agent_id = (
        payload.preferred_execution_agent_id
        if "preferred_execution_agent_id" in fields or project is None
        else project.default_execution_agent_id
    )
    requested_directory = (
        payload.current_directory
        if "current_directory" in fields or project is None
        else (
            project.default_current_directory
            if "preferred_execution_agent_id" not in fields
            else None
        )
    )
    workspace_mode = (command.initial_workspace_mode if command else None) or payload.workspace_mode or (project.git_workspace_mode if project and configuration.worktrees_enabled else None) or "local"
    if workspace_mode == "worktree" and not configuration.worktrees_enabled:
        raise SessionServiceError(409, "sessionTemplate.worktreesDisabled")
    item = ChatSession(
        id=creation_id or (uuid5(user_id, str(payload.run_id)) if payload.run_id and workspace_mode == "worktree" else uuid4()),
        user_id=user_id,
        project_id=payload.project_id,
        title=title or "Neue Session",
        title_generation_status=(TitleGenerationStatus.SKIPPED if title else TitleGenerationStatus.PENDING).value,
        model_config_id=configured_model,
        trust_level="private" if handoff_private else payload.trust_level.value if payload.trust_level else None,
        session_profile=configuration.model_dump(mode="json"),
        agent_profile_id=agent_profile_id,
        reasoning_effort=configured_reasoning.value if configured_reasoning else None,
        memory_mode=payload.memory_mode.value if "memory_mode" in fields else template.memory_mode,
        web_search_policy=payload.web_search_policy.value,
        preferred_execution_agent_id=agent_id,
        workspace_mode=workspace_mode,
        control_center=payload.control_center.model_dump(mode="json"),
    )
    return item, ai, requested_directory


def resolve_new_handoff_model(
    ai: AiSettings, item: ChatSession, *, private: bool, source_model_id: UUID | None,
) -> tuple[list[str], str]:
    from mato_loop_backend.providers.settings_service import available_model

    model_id = apply_session_ai(ai, item).default_model_id
    model = available_model(ai, model_id, ModelCapability.CHAT)
    provider = provider_for_session(ai, model)
    binding = handoff_model_binding(model, provider)
    # apply_session_ai already excludes inherited public defaults for private sessions.
    # Keep an explicit destination model; only a private source model may fill a gap.
    if private and binding is None:
        model = available_model(ai, source_model_id, ModelCapability.CHAT)
        binding = handoff_model_binding(model, provider_for_session(ai, model))
        if binding is None or binding[-1] != "private" or not model.supports_tools:
            raise SessionServiceError(409, "session.modelSelectionRequired")
        # Pin the approved private model even if the template has a per-agent override.
        item.model_config_id = model.id
        item.reasoning_effort = None
        configuration = SessionProfileSnapshot.model_validate(item.session_profile)
        if item.agent_profile_id in configuration.agent_models:
            configuration.agent_models.pop(item.agent_profile_id)
            item.session_profile = configuration.model_dump(mode="json")
    if binding is None or model is None:
        raise SessionServiceError(409, "session.modelUnavailable")
    if not model.supports_tools:
        raise SessionServiceError(409, "session.modelToolsUnavailable")
    return binding, model.name or model.model_id


def _worktree_failure_reason(session: ChatSession, exc: SessionServiceError) -> str:
    from mato_loop_backend.sessions.coding import WORKSPACE_ERROR_MESSAGES

    # Never include raw Git output or agent exception text in a channel prompt.
    cause = exc.__cause__
    params = (cause.params or {}) if isinstance(cause, ExecutionClientError) else {}
    step, exit_code, reason = (params.get(key) for key in ("step", "exitCode", "reason"))
    logger.info(
        "Awaiting worktree decision for session %s: %s computer=%s step=%s exit=%s reason=%s",
        session.id, exc.code, session.preferred_execution_agent_id,
        step if step in ("worktree_add", "read_tree") else "-",
        exit_code if type(exit_code) is int else "-",
        reason if reason in ("index_locked", "permission_denied", "timeout", "unknown") else "-",
    )
    if exc.code == "git.worktreeFailed":
        return {
            "index_locked": "Der Git-Index ist gesperrt.",
            "permission_denied": "Git fehlen die nötigen Zugriffsrechte.",
            "timeout": "Die Git-Operation hat zu lange gedauert.",
        }.get(reason, "Git konnte den Worktree nicht vorbereiten. Weitere Details sind nicht verfügbar.")
    return {
        **WORKSPACE_ERROR_MESSAGES,
        "executionAgent.revoked": "Der Computer ist nicht mehr verbunden.",
        "git.projectWorkspaceRequired": "Computer oder Verzeichnis passen nicht zum Projekt.",
        "git.repositoryCheckFailed": "Das Git-Repository konnte nicht geprüft werden.",
        "git.repositoryRootRequired": "Das Projektverzeichnis ist kein Repository-Stammverzeichnis.",
        "git.worktreePermissionDenied": "Die Zugriffsrechte für den Worktree fehlen.",
        "permission.denied": "Der Zugriff auf das Verzeichnis ist nicht erlaubt.",
        "session.invalidWorkingDirectory": "Das Arbeitsverzeichnis ist nicht verfügbar.",
    }.get(exc.code, "Die Vorbereitung ist fehlgeschlagen. Weitere Details sind nicht verfügbar.")


def _local_project_binding(session: ChatSession, project: Project | None) -> dict | None:
    path = session.current_directory
    agent_id = session.preferred_execution_agent_id
    if not project or not path or project.default_current_directory != path or project.default_execution_agent_id != agent_id:
        return None
    return {"mode": "local", "repository": path, "path": path, "targetBranch": project.git_target_branch,
            "executionAgentId": str(agent_id)}


async def resolve_initial_worktree(db: AsyncSession, run: AgentRun, session: ChatSession) -> Message | None:
    from mato_loop_backend.agent.questions import request_host_choice
    from mato_loop_backend.sessions.coding import persist_worktree_warning, select_session_workspace
    from mato_loop_backend.sessions.message_queue import rebind_chat_entries, workspace_binding
    from mato_loop_backend.tools.arguments import QuestionOption

    pending = session.coding_workspace["pendingWorktree"]
    directory = pending["directory"]
    owner, project_id = session.user_id, session.project_id
    options = {"retry": QuestionOption(label="Erneut versuchen", description="Worktree erneut erstellen.")}
    warning = ""
    if directory:
        path = directory if len(directory) <= 1500 else f"{directory[:700]}…{directory[-700:]}"
        warning = f" Ohne Worktree arbeitest du direkt in „{path}“. Änderungen dort sind nicht isoliert."
        options["local"] = QuestionOption(label="Ohne Worktree fortfahren")
    options["cancel"] = QuestionOption(label="Abbrechen", description="Session behalten, Ausführung stoppen.")
    while True:
        choice = await request_host_choice(
            AgentRuntime, db, run, session, key="worktree", header="Worktree nicht erstellt",
            question=f"Worktree konnte nicht erstellt werden. Grund: {pending['reason']}{warning} Wie möchtest du fortfahren?",
            options=options,
        )
        if choice not in ("retry", "local"):
            return None

        # Reacquire the original binding after the wait, not a changed project default.
        await AgentRuntime._ensure_user_active(db, owner, for_update=True)
        project = await db.get(Project, project_id, with_for_update=True, populate_existing=True) if project_id else None
        await db.refresh(session, with_for_update=True)
        if (session.user_id != owner or session.project_id != project_id or session.delete_at or session.archived_at
                or session.preferred_execution_agent_id != run.execution_agent_id or session.current_directory is not None
                or (session.coding_workspace or {}).get("pendingWorktree") != pending
                or (project_id and (not project or project.user_id != owner or project.archived_at or project.delete_at))):
            raise AgentRunError("session.workspaceChanged")
        previous = workspace_binding(session)
        try:
            if choice == "retry":
                if project is None or project.default_current_directory != directory:
                    raise SessionServiceError(409, "git.projectWorkspaceRequired")
                policy = await select_session_workspace(db, session, project, create=True, preparing_run_id=run.id)
            else:
                path, policy = await validate_execution_preferences(db, owner, run.execution_agent_id, directory)
                if not path or path != directory:
                    raise AgentRunError("session.workspaceChanged")
                session.current_directory = path
                session.coding_workspace = _local_project_binding(session, project)
        except SessionServiceError as exc:
            pending = {**pending, "reason": _worktree_failure_reason(session, exc)}
            session.coding_workspace = {"pendingWorktree": pending}
            continue
        break

    run.current_directory_snapshot = session.current_directory
    await add_directory_grant(db, session.id, run.execution_agent_id, session.current_directory, policy,
                              run.agent_profile_id, run.trust_level)
    await rebind_chat_entries(db, session, previous)
    notice = await persist_worktree_warning(db, session)
    if notice is None:
        notice = Message(
            session_id=session.id, role="assistant", trust_level=run.trust_level, attachments=[],
            content=("Der Worktree wurde erstellt." if choice == "retry" else
                     "Die Session läuft ohne Worktree weiter. Änderungen sind nicht isoliert."),
            provider_data={"_matoloop": {"origin": "host", "runId": str(run.id), "projectDirectoryNotice": True}},
        )
        db.add(notice)
        await db.flush()
    await db.commit()
    return notice


async def create_session(
    payload,
    user,
    db: AsyncSession,
    *,
    attachments: list[AttachmentInput] | None,
    storage_factory,
    session_serializer: PayloadSerializer,
    message_serializer: PayloadSerializer | Callable[..., dict[str, Any]],
    duplicate_submission,
    commit: bool = True,
    creation_id: UUID | None = None,
    title: str | None = None,
    message_source: str | None = None,
    start_implementation: bool = False,
    handoff_note: str | None = None,
    handoff_source_id: UUID | None = None,
    handoff_private: bool = False,
    handoff_source_model_id: UUID | None = None,
    expected_handoff_start: tuple[UUID, list[str], UUID | None, str | None, str] | None = None,
    ios_origin: bool = False,
    after_acceptance: Callable[[Callable[[], Awaitable[None]]], None] | None = None,
) -> dict[str, Any]:
    duplicate = await duplicate_submission(db, payload.run_id, user.id)
    if duplicate is not None:
        return duplicate
    content = payload.content.strip() if payload.content is not None else None
    from mato_loop_backend.sessions.commands import parse_command

    command = parse_command(content) if content else None
    if content == "" and not attachments:
        raise SessionServiceError(422, "validation.required", field="content")
    await db.execute(select(UserAccount.id).where(UserAccount.id == user.id).with_for_update(key_share=True))
    project = None
    if payload.project_id is not None:
        await require_group_permission(db, user.id, "projects")
        project = await db.scalar(
            select(Project)
            .where(Project.id == payload.project_id, Project.user_id == user.id)
            .with_for_update()
        )
        if project is None:
            raise SessionServiceError(404, "project.notFound", field="projectId")
        if project.delete_at is not None:
            raise SessionServiceError(409, "project.inTrash")
        if project.archived_at is not None:
            raise SessionServiceError(409, "project.archived")
        if payload.run_id is not None:
            duplicate = await duplicate_submission(db, payload.run_id, user.id)
            if duplicate is not None:
                return duplicate
    if creation_id is not None and content is None:
        existing = await get_owned_session(db, creation_id, user.id)
        if existing is not None:
            if existing.project_id != payload.project_id:
                raise SessionServiceError(409, "http.conflict")
            return {"session": await session_serializer(db, existing, last_message_at=None)}
    item, ai, requested_directory = await prepare_new_session(
        db, user.id, payload, project, command=command, creation_id=creation_id, title=title,
        start_implementation=start_implementation, handoff_private=handoff_private, lock_profile=True,
    )
    if expected_handoff_start is not None:
        binding, _ = resolve_new_handoff_model(ai, item, private=handoff_private, source_model_id=handoff_source_model_id)
        if (item.agent_profile_id, binding, item.preferred_execution_agent_id, requested_directory, item.workspace_mode) != expected_handoff_start:
            raise SessionServiceError(409, "session.queueContextChanged")
    ai = apply_session_ai(ai, item)
    ordinary_first_turn = (
        bool(content) and not attachments and command is None and project is None
        and item.workspace_mode == "local" and item.preferred_execution_agent_id is None
        and payload.active_file is None and message_source is None and handoff_source_id is None
        and not handoff_private and expected_handoff_start is None
    )
    model_id = ai.default_model_id
    if handoff_private and content is not None and expected_handoff_start is None:
        raise SessionServiceError(409, "session.queueContextChanged")
    agent_id = item.preferred_execution_agent_id
    current_directory, directory_policy = await validate_execution_preferences(
        db, user.id, agent_id, requested_directory, defer_unavailable=content is not None,
    )
    item.current_directory = current_directory
    if item.workspace_mode == "worktree":
        from mato_loop_backend.sessions.coding import (
            prepare_initial_worktree,
            select_session_workspace,
        )

        create_worktree = payload.workspace_path is None
        try:
            if create_worktree:
                directory_policy = await prepare_initial_worktree(db, item, project)
            else:
                directory_policy = await select_session_workspace(db, item, project, payload.workspace_path)
            current_directory = item.current_directory
        except SessionServiceError as exc:
            if command is not None or not create_worktree:
                raise
            # Empty sessions and cancelled runs must also wait for an explicit decision on the next turn.
            item.coding_workspace = {"pendingWorktree": {
                "directory": current_directory, "reason": _worktree_failure_reason(item, exc),
            }}
            item.current_directory = current_directory = None
            item.workspace_mode = "local"
    if item.workspace_mode == "local" and not item.coding_workspace and project:
        item.coding_workspace = _local_project_binding(item, project)
    try:
        db.add(item)
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        duplicate = await duplicate_submission(db, payload.run_id, user.id)
        if duplicate is not None:
            return duplicate
        raise SessionServiceError(409, "http.conflict") from exc
    from mato_loop_backend.sessions.coding import persist_worktree_warning

    await persist_worktree_warning(db, item)
    item_id = item.id
    item_project_id = item.project_id
    session_storage = storage_factory()
    if model_available(ai, model_id):
        selected_model = model_for_session(ai, model_id)
        selected_provider = provider_for_session(ai, selected_model)
        assert selected_model is not None and selected_provider is not None
        trust_level = effective_model_trust(selected_provider, selected_model)
        if content is not None:
            await add_directory_grant(
                db,
                item.id,
                agent_id,
                current_directory,
                directory_policy,
                item.agent_profile_id,
                trust_level.value,
            )
        if (project and project.default_execution_agent_id is not None
                and project.default_execution_agent_id == agent_id and project.default_current_directory):
            tools, _ = await load_agent_profile_tools(db, user.id, item.agent_profile_id, trust_level)
            if (tools.tool_availability.get("read", True)
                    and tool_execution_policy(tools, "filesystem.read") == ToolExecutionPolicy.AUTO
                    and tool_execution_policy(tools, "working_directory.external") != ToolExecutionPolicy.DISABLED):
                db.add(PermissionGrant(
                    session_id=item.id,
                    capability="category.read",
                    resource_type="execution_path",
                    resource_scope=execution_directory_scope(agent_id, project.default_current_directory, recursive=True),
                    agent_profile_id=item.agent_profile_id,
                    trust_level=trust_level.value,
                ))
    request_id = payload.run_id
    await db.flush()
    dispatch: Callable[[], Awaitable[None]] | None = None

    def defer_dispatch(callback: Callable[[], Awaitable[None]]) -> None:
        nonlocal dispatch
        dispatch = callback

    try:
        await asyncio.to_thread(session_storage.provision, item_id, item_project_id, user_id=user.id)
        if content is None:
            if handoff_note is not None:
                await save_handoff_note(db, item, uuid5(item_id, "handoff-note"), handoff_note,
                                        handoff_source_id, private=handoff_private)
            if commit:
                await ChatHistoryService._commit(db)
            else:
                await db.flush()
        else:
            run = await AgentRuntime.start(
                db,
                item,
                content,
                run_id=request_id,
                attachments=attachments,
                active_file=await active_file_payload(payload.active_file, item, db),
                **({"prepared_session_ai": ai} if ordinary_first_turn else {}),
                **({"ios_origin": True} if ios_origin else {}),
                **({"after_acceptance": defer_dispatch} if ordinary_first_turn and after_acceptance is not None else {}),
                **({"message_source": message_source} if message_source else {}),
                **({"handoff_source_id": handoff_source_id} if handoff_source_id is not None else {}),
                **({"expected_handoff_model": expected_handoff_start[1]} if expected_handoff_start is not None else {}),
            )
    except (OSError, SessionStorageError) as exc:
        await db.rollback()
        logger.exception("Session storage could not be provisioned")
        raise SessionServiceError(500, "session.storageUnavailable") from exc
    except AgentRunError as exc:
        await db.rollback()
        try:
            await asyncio.to_thread(
                session_storage.remove_session, item_id, item_project_id
            )
        except Exception:
            logger.exception("Unpersisted session storage could not be removed")
        raise SessionServiceError(409, exc.code, params=exc.params) from exc
    except IntegrityError as exc:
        await db.rollback()
        try:
            await asyncio.to_thread(
                session_storage.remove_session, item_id, item_project_id
            )
        except Exception:
            logger.exception("Unpersisted session storage could not be removed")
        duplicate = await duplicate_submission(db, payload.run_id, user.id)
        if duplicate is not None:
            return duplicate
        raise SessionServiceError(409, "http.conflict") from exc
    except Exception:
        await db.rollback()
        raise
    try:
        await db.refresh(item)
        if content is None:
            return {"session": await session_serializer(db, item, last_message_at=None)}
        user_message = await latest_user_message(db, item.id)
        result = {
            "session": await session_serializer(
                db, item, last_message_at=user_message.created_at,
                **({"session_ai": ai} if ordinary_first_turn else {}),
            ),
            "message": message_serializer(user_message),
            "runId": str(run.id),
            "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
            "modelName": run.model_name,
            **run_timing_payload(run),
        }
    except BaseException:
        # A committed submission must still run if building its acknowledgement fails.
        if dispatch is not None:
            await dispatch()
        raise
    if dispatch is not None and after_acceptance is not None:
        after_acceptance(dispatch)
    return result


async def save_handoff_note(
    db: AsyncSession, session: ChatSession, message_id: UUID, content: str, source_id: UUID, *, private: bool,
) -> None:
    if private:
        if session.trust_level == "public":
            raise SessionServiceError(409, "session.handoffPrivateTarget")
        if session.trust_level is None:
            session.trust_level = "private"
    message = await db.get(Message, message_id)
    if message is not None:
        if message.session_id != session.id:
            raise SessionServiceError(409, "http.conflict")
        return
    message = Message(
        id=message_id, session_id=session.id, role="user", content=content,
        trust_level="private" if private else "public", source_type="app",
        provider_data={"_matoloop": {"source": {"type": "sessionHandoff", "noteOnly": True, "sessionId": str(source_id)}}},
    )
    db.add(message)
    await db.flush()
    await EpisodeIndexService.enqueue(db, message)


async def active_file_payload(
    active_file, session: ChatSession, db: AsyncSession
) -> dict[str, Any] | None:
    if active_file is None:
        return None
    if active_file.root == "vfs":
        from mato_loop_backend.files.vfs import VFS, StorageSettings

        settings = await SettingsStore.load(db, StorageSettings, user_id=session.user_id)
        if settings.binding(session.user_id) != active_file.root_identity:
            raise SessionServiceError(409, "file.changed", field="activeFile")
        try:
            tree = VFS(db, session.user_id, settings, await SettingsStore.load(db, InstanceLimits))
            target = await tree.resolve(active_file.path)
            tree._personal(target)
        except RootFileError as exc:
            raise SessionServiceError(422, "validation.invalid", field="activeFile") from exc
        return active_file.model_dump(by_alias=True)
    if active_file.root == "onedrive":
        from mato_loop_backend.integrations.microsoft365.client import (
            GraphClient,
            Microsoft365Config,
            Microsoft365Error,
        )
        from mato_loop_backend.integrations.microsoft365.oauth import access_token
        from mato_loop_backend.integrations.microsoft365.onedrive import inspect_item
        from mato_loop_backend.integrations.microsoft365.onedrive import payload as drive_payload
        from mato_loop_backend.settings import load_effective_integrations

        integrations = await load_effective_integrations(db, session.user_id)
        instance = next(
            (item for item in integrations.instances
             if item.id == active_file.integration_id and item.enabled
             and item.integration_type == "microsoft365"
             and item.adapter_type == "microsoft_graph"),
            None,
        )
        if instance is None:
            raise SessionServiceError(422, "validation.invalid", field="activeFile")
        try:
            config = Microsoft365Config.model_validate(instance.config)
            item = await inspect_item(
                GraphClient(await access_token(instance)), config, active_file.item_id
            )
            current = drive_payload(item, config)
            if current["isFolder"] or current["path"] != active_file.path:
                raise SessionServiceError(422, "validation.invalid", field="activeFile")
        except Microsoft365Error as exc:
            raise SessionServiceError(422, "validation.invalid", field="activeFile") from exc
        return {
            "root": "onedrive",
            "integrationId": str(instance.id),
            "itemId": current["id"],
            "path": current["path"],
            "dirty": active_file.dirty,
        }
    if active_file.root == "session":
        try:
            identity = UUID(active_file.root_identity)
            path = RootFileService(UUID(int=0)).normalize_relative_path(active_file.path)
        except (RootFileError, TypeError, ValueError) as exc:
            raise SessionServiceError(422, "validation.invalid", field="activeFile") from exc
        if str(identity) != active_file.root_identity or path == ".":
            raise SessionServiceError(422, "validation.invalid", field="activeFile")
        if identity != session.id and (
            session.project_id is None
            or await db.scalar(
                select(ChatSession.id)
                .where(
                    ChatSession.id == identity,
                    ChatSession.user_id == session.user_id,
                    ChatSession.project_id == session.project_id,
                    ChatSession.session_type == "chat",
                )
                .with_for_update()
            )
            is None
        ):
            raise SessionServiceError(422, "validation.invalid", field="activeFile")
    else:
        try:
            path = _absolute_path(active_file.path)
        except ValueError as exc:
            raise SessionServiceError(422, "validation.invalid", field="activeFile") from exc
        if (
            active_file.root_identity is not None
            or active_file.execution_agent_id != session.preferred_execution_agent_id
        ):
            raise SessionServiceError(422, "validation.invalid", field="activeFile")
    return {
        "root": active_file.root,
        **(
            {"rootIdentity": active_file.root_identity}
            if active_file.root == "session"
            else {"executionAgentId": str(active_file.execution_agent_id)}
        ),
        "path": path,
        "sha256": active_file.sha256,
        "dirty": active_file.dirty,
    }


async def continue_run(
    session_id: UUID,
    run_id: UUID,
    payload,
    user,
    db: AsyncSession,
    *,
    attachments: list[AttachmentInput] | None,
    owned_session_query,
    message_serializer: MessageSerializer,
    voice: bool = False,
    voice_question_id: UUID | None = None,
    voice_context: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    session = await owned_session_query(db, session_id, user.id, for_update=True)
    if session is None:
        raise SessionServiceError(404, "session.notFound")
    from mato_loop_backend.sessions.archive import is_session_archived

    if await is_session_archived(db, session):
        raise SessionServiceError(409, "session.archived")
    message = await db.scalar(
        select(Message).where(Message.id == payload.message_id).options(selectinload(Message.attachments))
    )
    if message is not None:
        if message.session_id != session_id or (message.provider_data or {}).get("_matoloop", {}).get("continuationRunId") != str(run_id):
            raise SessionServiceError(409, "http.conflict")
        return {"message": message_serializer(message), "runId": str(run_id)}
    content = payload.content.strip()
    from mato_loop_backend.sessions.commands import parse_command

    if parse_command(content) is not None:
        raise SessionServiceError(409, "session.runAlreadyActive")
    if not content and not attachments:
        raise SessionServiceError(422, "validation.required", field="content")
    run = await db.scalar(select(AgentRun).where(
        AgentRun.id == run_id,
        AgentRun.session_id == session_id,
        AgentRun.parent_run_id.is_(None),
    ).with_for_update().execution_options(populate_existing=True))
    if run is None or run.status not in ACTIVE_RUN_STATUSES:
        raise SessionServiceError(409, "session.runInactive")
    if voice:
        if run.automation_origin or run.status == 'waiting_approval' or (run.status == 'waiting_input') != bool(voice_question_id):
            return {"requiresUi": True}
        if voice_question_id and not await db.scalar(select(QuestionRequest.id).where(
            QuestionRequest.id == voice_question_id, QuestionRequest.session_id == session.id,
            QuestionRequest.run_id == run.id, QuestionRequest.status == 'pending',
            QuestionRequest.questions[0]['type'].as_string().in_(('free_text', 'single_choice', 'multiple_choice')),
        ).with_for_update()):
            return {"requiresUi": True}
    requested_profile = getattr(payload, "agent_profile_id", None)
    if requested_profile is not None:
        from mato_loop_backend.settings.effective import session_agent_allowed

        await validate_agent_profile(db, user.id, requested_profile)
        if not session_agent_allowed(session, requested_profile):
            raise SessionServiceError(409, "agentProfile.selectedUnavailable", field="agentProfileId")
    reservation = AgentRuntime.reserve_continuation(run_id, queued=run.status == "queued")
    if reservation is None:
        raise SessionServiceError(409, "session.runInactive")
    attachment_service = AttachmentService()
    created = []
    accepted = False
    try:
        attachment_service.settings = await SettingsStore.load(db, InstanceLimits)
        active_file = await active_file_payload(payload.active_file, session, db)
        message = Message(
            id=payload.message_id,
            session_id=session_id,
            role="user",
            content=content,
            trust_level=run.trust_level,
            source_type="app",
            provider_data={"_matoloop": {
                "continuationRunId": str(run_id),
                **({"voice": True} if voice else {}),
                **({"voiceContext": voice_context} if voice and not voice_question_id and voice_context else {}),
                **({"requestedAgentProfileId": str(requested_profile)} if requested_profile is not None else {}),
                **({"activeFile": active_file} if active_file is not None else {}),
            }},
        )
        db.add(message)
        await db.flush()
        await EpisodeIndexService.enqueue(db, message)
        for position, attachment in enumerate(attachments or []):
            created.append(await attachment_service.create_attachment(
                db, message, attachment.data, attachment.mime_type,
                kind=attachment.kind, filename=attachment.filename,
                position=position, metadata=attachment.metadata, category="user_upload",
            ))
        await db.commit()
        accepted = True
    except BaseException:
        await db.rollback()
        for item in created:
            try:
                await attachment_service.discard(item, session_id)
            except BaseException:
                logger.exception("Could not discard failed continuation attachment")
        raise
    finally:
        AgentRuntime.finish_continuation(run_id, reservation, accepted=accepted, voice=voice)
    await db.refresh(message, ["attachments"])
    return {"message": message_serializer(message), "runId": str(run_id)}


async def start_message(db: AsyncSession, item: ChatSession, content: str, profile_id: UUID, **runtime_options) -> AgentRun:
    await validate_agent_profile(db, item.user_id, profile_id)
    if await db.scalar(select(Message.id).where(
        Message.session_id == item.id,
        Message.provider_data["_matoloop"]["source"]["noteOnly"].as_boolean().is_distinct_from(True),
    ).limit(1)) is None:
        ai = apply_session_ai(await load_effective_ai(db, item.user_id), item, profile_id)
        # Only grant the saved selection. The run validates it before using the computer.
        directory = item.current_directory
        agent = await db.get(ExecutionAgent, item.preferred_execution_agent_id) if item.preferred_execution_agent_id else None
        directory_policy = None
        if (directory and agent and agent.user_id == item.user_id and agent.revoked_at is None
                and await group_allows_computer(db, agent)):
            directory_policy = execution_filesystem_policy(agent, directory)
        model = model_for_session(ai, runtime_options.get("model_id_override") or ai.default_model_id)
        provider = provider_for_session(ai, model)
        await add_directory_grant(
            db, item.id, item.preferred_execution_agent_id, directory, directory_policy,
            profile_id, effective_model_trust(provider, model).value if provider and model else None,
        )
    return await AgentRuntime.start(db, item, content, **runtime_options)


async def recover_project_directory(
    db: AsyncSession, run: AgentRun, session: ChatSession, message: Message,
    agent: ExecutionAgent, client: ExecutionClient,
) -> Message:
    from mato_loop_backend.sessions.message_queue import (
        rebind_chat_entries,
        stale_workspace_file,
        workspace_binding,
    )

    project_id, owner_id = session.project_id, session.user_id
    previous = [str(agent.id), run.current_directory_snapshot]
    project_query = select(Project.default_current_directory).where(
        Project.id == project_id, Project.user_id == owner_id, Project.default_execution_agent_id == agent.id,
        Project.archived_at.is_(None), Project.delete_at.is_(None),
    )
    target = await db.scalar(project_query)
    if not target or target == run.current_directory_snapshot:
        raise AgentRunError("session.directoryUnavailable")
    if execution_filesystem_policy(agent, target) == "deny":
        raise AgentRunError("permission.denied")
    await db.commit()
    try:
        directory = await client.request("filesystem.resolve", {"path": target}, DirectoryResult)
    except ExecutionClientError as exc:
        raise AgentRunError("session.directoryUnavailable") from exc

    await AgentRuntime._ensure_user_active(db, owner_id, for_update=True)
    if directory.path != target or await db.scalar(project_query.with_for_update(read=True)) != target:
        raise AgentRunError("session.workspaceChanged")
    current = await db.get(ChatSession, session.id, with_for_update=True, populate_existing=True)
    if (current is None or current.user_id != owner_id or current.project_id != project_id
            or current.delete_at is not None or current.archived_at is not None
            or workspace_binding(current) != previous):
        raise AgentRunError("session.workspaceChanged")

    current.current_directory = run.current_directory_snapshot = target
    current.workspace_mode = "local"
    current.coding_workspace = None
    await rebind_chat_entries(db, current, previous)
    metadata = (message.provider_data or {}).get("_matoloop", {})
    if stale_workspace_file(metadata.get("activeFile"), previous[1]):
        message.provider_data = {
            **message.provider_data, "_matoloop": {key: value for key, value in metadata.items() if key != "activeFile"},
        }
    notice = Message(
        session_id=current.id, role="assistant", trust_level=run.trust_level,
        content="Das bisherige Arbeitsverzeichnis ist nicht verfügbar. Die Session verwendet jetzt das Standardverzeichnis des Projekts.",
        provider_data={"_matoloop": {"origin": "host", "runId": str(run.id), "projectDirectoryNotice": True}},
        created_at=datetime.now(UTC), attachments=[],
    )
    db.add(notice)
    await db.flush()
    return notice


async def send_message(
    session_id: UUID,
    payload,
    user,
    db: AsyncSession,
    *,
    attachments: list[AttachmentInput] | None,
    owned_session_query,
    duplicate_submission,
    message_serializer: MessageSerializer,
    voice: bool = False,
    siri_reply: str | None = None,
    ios_origin: bool = False,
) -> dict[str, Any]:
    await db.execute(select(UserAccount.id).where(UserAccount.id == user.id).with_for_update(key_share=True))
    item = await owned_session_query(db, session_id, user.id, for_update=True)
    if item is None:
        raise SessionServiceError(404, "session.notFound")
    duplicate = await duplicate_submission(
        db, payload.run_id, user.id, requested_session_id=session_id
    )
    if duplicate is not None:
        return duplicate
    content = payload.content.strip()
    from mato_loop_backend.voice.admission import active_connection

    if await active_connection(db, session_id):
        raise SessionServiceError(409, "voice.busy")
    if not content and not attachments:
        raise SessionServiceError(422, "validation.required", field="content")
    after_run_id = getattr(payload, "after_run_id", None)
    if after_run_id is not None and not getattr(payload, "enqueue", False):
        raise SessionServiceError(422, "validation.invalid", field="after_run_id")
    expected_worktree_path = getattr(payload, "expected_worktree_path", None)
    if expected_worktree_path is not None and (
        item.workspace_mode != "worktree" or (item.coding_workspace or {}).get("path") != expected_worktree_path
    ):
        raise SessionServiceError(409, "session.queueContextChanged")
    if getattr(payload, "enqueue", False):
        from mato_loop_backend.sessions.message_queue import enqueue, schedule_delivery

        request_id = payload.run_id or uuid4()
        entry = await enqueue(db, item, request_id, {
            "content": content,
            **({"_voice": True} if voice else {}),
            **({"_iosOrigin": True} if ios_origin else {}),
            **({"agent_profile_id": str(payload.agent_profile_id)} if payload.agent_profile_id else {}),
            "active_file": await active_file_payload(payload.active_file, item, db),
        }, attachments, after_run_id=after_run_id)
        await db.commit()
        if entry is not None:
            schedule_delivery(session_id)
        return {"queued": True, "runId": str(request_id)}
    if await db.scalar(
        select(AgentRun.id).where(
            AgentRun.session_id == session_id,
            AgentRun.parent_run_id.is_(None),
            AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        )
    ) is not None:
        raise SessionServiceError(409, "session.runAlreadyActive")
    requested_profile = (
        payload.agent_profile_id or await default_agent_profile_id(db, item.user_id)
        if "agent_profile_id" in payload.model_fields_set
        else item.agent_profile_id
    )
    try:
        run = await start_message(
            db,
            item,
            content,
            requested_profile,
            run_id=payload.run_id,
            attachments=attachments,
            active_file=await active_file_payload(payload.active_file, item, db),
            **({"voice_transcript": True} if voice else {}),
            **({"siri_reply": siri_reply} if siri_reply is not None else {}),
            **({"ios_origin": True} if ios_origin else {}),
            **(
                {"agent_profile_id_override": requested_profile}
                if "agent_profile_id" in payload.model_fields_set
                else {}
            ),
        )
    except AgentRunError as exc:
        raise SessionServiceError(409, exc.code, params=exc.params) from exc
    except IntegrityError as exc:
        await db.rollback()
        duplicate = await duplicate_submission(
            db, payload.run_id, user.id, requested_session_id=session_id
        )
        if duplicate is not None:
            return duplicate
        raise SessionServiceError(409, "http.conflict") from exc
    user_message = await latest_user_message(db, item.id)
    return {
        "runId": str(run.id),
        **({"siriPush": siri_reply != "off"} if siri_reply is not None else {}),
        "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
        "sessionTrustLevel": item.trust_level,
        "modelName": run.model_name,
        **run_timing_payload(run),
        "message": message_serializer(user_message),
    }


async def update_session(
    session_id: UUID,
    payload,
    user,
    db: AsyncSession,
    *,
    storage_factory,
    owned_session_query,
    session_serializer: PayloadSerializer,
    voice_connection_id: UUID | None = None,
) -> dict[str, Any]:
    fields = payload.model_fields_set
    new_project_name = payload.new_project_name
    apply_project_defaults = payload.apply_project_defaults
    if new_project_name is not None or payload.project_id is not None or apply_project_defaults:
        await require_group_permission(db, user.id, "projects")
    if new_project_name is not None:
        if "project_id" in fields or apply_project_defaults:
            raise SessionServiceError(422, "validation.invalid", field="newProjectName")
        # Use the same move guards as for an existing project.
        payload = payload.model_copy(update={"project_id": uuid4()})
        fields = payload.model_fields_set
    if apply_project_defaults and ("project_id" not in fields or payload.project_id is None):
        raise SessionServiceError(422, "validation.invalid", field="applyProjectDefaults")
    execution_fields = {
        "preferred_execution_agent_id",
        "current_directory",
    }
    policy_fields = {
        "session_template_id",
        "session_profile",
        "project_id",
        "memory_mode",
        "model_id",
        "agent_profile_id",
        "reasoning_effort",
        "web_search_policy",
        "preferred_execution_agent_id",
        "current_directory",
    }
    source_binding = None
    resolved_switch = None
    remembered_directory = None
    restored_directory = False
    target_id = payload.preferred_execution_agent_id
    # Probe the target before taking the session row lock. Project defaults use their existing move flow.
    if "preferred_execution_agent_id" in fields and target_id is not None and not apply_project_defaults:
        source = await owned_session_query(db, session_id, user.id)
        if source is None:
            raise SessionServiceError(404, "session.notFound")
        source_binding = (source.preferred_execution_agent_id, source.current_directory, source.workspace_mode,
                          source.project_id, source.coding_workspace)
        if target_id != source.preferred_execution_agent_id:
            target_binding = await computer_switch_binding(db, user.id, target_id)
            if "current_directory" in fields:
                resolved_switch = await validate_execution_preferences(
                    db, user.id, target_id, payload.current_directory, switching_computer=True,
                )
            else:
                remembered_directory = (source.computer_directories or {}).get(str(target_id))
                directory, directory_policy, restored_directory = await resolve_computer_switch(
                    db, user.id, target_id, source_binding[0], source_binding[1], source_binding[4],
                    remembered_directory=remembered_directory,
                )
                resolved_switch = directory, directory_policy
    if fields & (policy_fields | {"control_center", "todos_collapsed", "trust_level"}):
        if fields & execution_fields or apply_project_defaults:
            await db.execute(select(UserAccount.id).where(UserAccount.id == user.id).with_for_update(key_share=True))
        if source_binding is None:
            await db.scalar(
                select(ChatSession.id)
                .where(ChatSession.id == session_id, ChatSession.user_id == user.id)
                .with_for_update()
            )
    item = await owned_session_query(db, session_id, user.id, **({"for_update": True} if source_binding is not None else {}))
    if item is None:
        raise SessionServiceError(404, "session.notFound")
    if source_binding is not None and source_binding != (
        item.preferred_execution_agent_id, item.current_directory, item.workspace_mode, item.project_id,
        item.coding_workspace,
    ):
        raise SessionServiceError(409, "session.workspaceChanged")
    if (resolved_switch is not None and "current_directory" not in fields
            and remembered_directory != (item.computer_directories or {}).get(str(target_id))):
        raise SessionServiceError(409, "session.workspaceChanged")
    from mato_loop_backend.voice.admission import active_connection

    if voice_connection_id is not None:
        connection = await active_connection(db, session_id)
        if (not connection or connection.id != voice_connection_id
                or connection.user_id != user.id or connection.status != "active"):
            raise SessionServiceError(409, "voice.notActive")
        if fields == {"session_profile"} and payload.session_profile is not None:
            # The compact composer sends the whole profile for one agent's model/effort.
            stored = SessionProfileSnapshot.model_validate(item.session_profile or {})
            choice = payload.session_profile.agent_models.get(item.agent_profile_id)
            if choice is None or payload.session_profile != stored.model_copy(update={
                "agent_models": {**stored.agent_models, item.agent_profile_id: choice},
                # The profile write below always keeps server-owned state, even for stale clients.
                "context_state": payload.session_profile.context_state,
                "model_reselection_agent_ids": payload.session_profile.model_reselection_agent_ids,
            }):
                raise SessionServiceError(409, "voice.busy")
        elif fields != {"agent_profile_id"}:
            raise SessionServiceError(409, "voice.busy")
    elif fields & (policy_fields | {"trust_level"}) and await active_connection(db, session_id):
        raise SessionServiceError(409, "voice.busy")
    original_settings = None
    active_run_ids = []
    if fields & policy_fields:
        from mato_loop_backend.sessions.archive import is_session_archived

        if await is_session_archived(db, item):
            raise SessionServiceError(409, "session.archived")
        active_run_ids = list((await db.scalars(
            select(AgentRun.id).where(
                AgentRun.session_id == session_id,
                AgentRun.parent_run_id.is_(None),
                AgentRun.status.in_(ACTIVE_RUN_STATUSES),
            )
        )).all())
        if active_run_ids:
            if "project_id" in fields:
                raise SessionServiceError(409, "session.runAlreadyActive")
            original_settings = RunSessionSettings.model_validate(item)
    source_project_id = item.project_id
    target_project_id = (
        payload.project_id if "project_id" in fields else source_project_id
    )
    if apply_project_defaults and target_project_id == source_project_id:
        raise SessionServiceError(422, "validation.invalid", field="applyProjectDefaults")
    target_project = None
    if new_project_name is not None:
        target_project = Project(id=target_project_id, user_id=user.id, name=new_project_name)
    elif target_project_id is not None and target_project_id != source_project_id:
        target_project = await db.scalar(
            select(Project)
            .where(
                Project.id == target_project_id,
                Project.user_id == user.id,
                Project.archived_at.is_(None),
                Project.delete_at.is_(None),
            )
            .with_for_update()
        )
        if target_project is None:
            raise SessionServiceError(404, "project.notFound", field="projectId")
    switch_workspace = False
    create_worktree = False
    if apply_project_defaults and target_project is not None:
        defaults = {}
        if target_project.default_session_template_id is not None:
            defaults["session_template_id"] = target_project.default_session_template_id
        create_worktree = target_project.git_workspace_mode == "worktree"
        switch_workspace = create_worktree or target_project.default_execution_agent_id is not None
        if switch_workspace:
            defaults.update(
                preferred_execution_agent_id=target_project.default_execution_agent_id,
                current_directory=target_project.default_current_directory,
            )
        payload = payload.model_copy(update=defaults)
        fields = payload.model_fields_set
    if "session_template_id" in fields:
        from mato_loop_backend.sessions.templates import load_template

        template = await load_template(db, user.id, payload.session_template_id)
        payload = payload.model_copy(update={
            "session_profile": template.snapshot(),
            "agent_profile_id": template.start_agent_id,
            "model_id": template.model_id,
            "reasoning_effort": template.reasoning_effort,
            "memory_mode": MemoryMode(template.memory_mode),
        })
        fields = payload.model_fields_set
    target_profile_id = (
        payload.agent_profile_id or await default_agent_profile_id(db, item.user_id)
        if "agent_profile_id" in fields
        else item.agent_profile_id
    )
    if target_project_id != source_project_id:
        await _ensure_session_move_has_no_external_file_references(db, session_id)
    if target_project_id != source_project_id:
        for grant in list(
            (
                await db.scalars(
                    select(PermissionGrant).where(
                        PermissionGrant.session_id == session_id
                    )
                )
            ).all()
        ):
            await db.delete(grant)
    if (
        "agent_profile_id" in fields
        and target_profile_id
        != item.agent_profile_id
    ) or (
        "session_profile" in fields
        and payload.session_profile is not None
        and payload.session_profile.model_dump(exclude={"agent_models", "context_state", "assistant_context", "keyboard_agent_ids", "model_reselection_agent_ids"})
        != SessionProfileSnapshot.model_validate(item.session_profile or {}).model_dump(exclude={"agent_models", "context_state", "assistant_context", "keyboard_agent_ids", "model_reselection_agent_ids"})
    ):
        await db.execute(
            delete(PermissionGrant).where(
                PermissionGrant.session_id == session_id,
                PermissionGrant.run_id.is_(None),
            )
        )
    if "title" in fields and payload.title is not None:
        item.title = payload.title
        item.title_generation_status = TitleGenerationStatus.SKIPPED.value
    if "pinned" in fields and payload.pinned is not None:
        item.is_pinned = payload.pinned
    if "control_center" in fields:
        control_center = payload.control_center.model_dump(mode="json")
        previous = item.control_center or {}
        for key in ("todos_collapsed", "git_review"):
            if key in previous:
                control_center[key] = previous[key]
        browser = next((tab for tab in previous.get("tabs", []) if tab.get("app_id") == "browser"), None)
        tabs = control_center["tabs"]
        has_browser = any(tab["app_id"] == "browser" for tab in tabs)
        browser_action = payload.browser_tab_action
        if browser_action == "add" and not has_browser:
            raise SessionServiceError(422, "validation.invalid", field="control_center")
        if previous.get("browser_tab_handled") or browser_action == "remove":
            control_center["browser_tab_handled"] = True
        # Full layout writes may be stale. Only explicit actions change browser membership.
        if browser_action == "remove" or (browser is None and browser_action != "add"):
            if has_browser:
                control_center["tabs"] = [tab for tab in tabs if tab["app_id"] != "browser"]
                if control_center["active_app_id"] == "browser":
                    control_center["active_app_id"] = "session"
        elif browser is not None and not has_browser:
            if len(tabs) >= 21:
                raise SessionServiceError(409, "http.conflict", field="control_center")
            tabs.append(browser)
        item.control_center = control_center
    if "todos_collapsed" in fields and payload.todos_collapsed is not None:
        item.control_center = {
            **(item.control_center or {}), "todos_collapsed": payload.todos_collapsed,
        }
    selection_settings = None
    if fields & {"model_id", "agent_profile_id", "session_profile"}:
        selection_settings = await load_effective_ai(db, user.id)
        previous_trust = session_model_trust(selection_settings, item)
    if "session_profile" in fields and payload.session_profile is not None:
        from mato_loop_backend.sessions.templates import validate_session_profile

        await validate_session_profile(
            db, user.id, payload.session_profile,
            model_id=payload.model_id if "model_id" in fields else item.model_config_id,
            previous=SessionProfileSnapshot.model_validate(item.session_profile or {}),
        )
        # Context changes use revision-checked state, not profile metadata.
        # update_session holds the owner-bound session row lock before profile effects.
        await db.refresh(item, attribute_names=["session_profile"])
        stored_profile = SessionProfileSnapshot.model_validate(item.session_profile or {})
        configuration = payload.session_profile.model_copy(update={
            "context_state": stored_profile.context_state,
            "model_reselection_agent_ids": [
                agent_id for agent_id in stored_profile.model_reselection_agent_ids
                if not (
                    "session_template_id" not in fields
                    and (choice := payload.session_profile.agent_models.get(agent_id)) is not None
                    and choice.model_id is not None
                    and choice.model_id != getattr(stored_profile.agent_models.get(agent_id), "model_id", None)
                )
            ],
        })
        item.session_profile = configuration.model_dump(mode="json")
    if fields & {"session_profile", "agent_profile_id"}:
        from mato_loop_backend.settings.effective import session_agent_allowed

        if not session_agent_allowed(item, target_profile_id):
            raise SessionServiceError(422, "agentProfile.selectedUnavailable")
    if "trust_level" in fields:
        if payload.trust_level is None:
            raise SessionServiceError(422, "validation.required", field="trustLevel")
        item.trust_level = payload.trust_level.value
    if selection_settings is not None:
        if "model_id" in fields:
            if payload.model_id is not None and not model_available(selection_settings, payload.model_id):
                raise SessionServiceError(400, "session.modelUnavailable")
            item.model_config_id = payload.model_id
            if payload.model_id is not None and "session_template_id" not in fields:
                configuration = SessionProfileSnapshot.model_validate(item.session_profile or {})
                if target_profile_id in configuration.model_reselection_agent_ids:
                    configuration.model_reselection_agent_ids.remove(target_profile_id)
                    item.session_profile = configuration.model_dump(mode="json")
        ai = apply_session_ai(selection_settings, item, target_profile_id, previous=previous_trust)
        if ai._model_selection_error == "session.privateModelRequired":
            raise SessionServiceError(409, ai._model_selection_error)
        if fields != {"agent_profile_id"} and not ai._model_selection_error:
            if not model_available(ai, ai.default_model_id):
                raise SessionServiceError(409, "session.modelUnavailable")
            if not model_supports_tools(ai, ai.default_model_id):
                raise SessionServiceError(409, "session.modelToolsUnavailable")
    if "agent_profile_id" in fields:
        await validate_agent_profile(db, user.id, target_profile_id)
        item.agent_profile_id = target_profile_id
    if "reasoning_effort" in fields:
        item.reasoning_effort = (
            payload.reasoning_effort.value if payload.reasoning_effort else None
        )
    if "memory_mode" in fields and payload.memory_mode is not None:
        item.memory_mode = payload.memory_mode.value
    if "web_search_policy" in fields and payload.web_search_policy is not None:
        item.web_search_policy = payload.web_search_policy.value
    if create_worktree:
        if not payload.preferred_execution_agent_id or not payload.current_directory:
            raise SessionServiceError(409, "git.projectWorkspaceRequired")
        if not (item.session_profile or {}).get("worktrees_enabled", False):
            raise SessionServiceError(409, "sessionTemplate.worktreesDisabled")
    elif fields & execution_fields:
        ai = apply_session_ai(await load_effective_ai(db, user.id), item, target_profile_id)
        model = model_for_session(ai, ai.default_model_id)
        provider = provider_for_session(ai, model)
        agent_id = (
            payload.preferred_execution_agent_id
            if "preferred_execution_agent_id" in fields
            else item.preferred_execution_agent_id
        )
        current_directory = (
            payload.current_directory
            if "current_directory" in fields
            else item.current_directory
        )
        selected_new_agent = (
            "preferred_execution_agent_id" in fields
            and agent_id != item.preferred_execution_agent_id
        )
        previous_directory = item.current_directory
        if resolved_switch is not None:
            target = await owned_computer(db, user.id, target_id, lock="share")
            generation = execution_agent_connections.generation(target_id)
            if target is None or generation is None:
                raise SessionServiceError(409, "executionAgent.unavailable")
            if target_binding != (target.revision, generation):
                raise SessionServiceError(409, "session.workspaceChanged")
            item.current_directory, directory_policy = resolved_switch
        else:
            if selected_new_agent and "current_directory" not in fields:
                current_directory = None
            item.current_directory, directory_policy = await validate_execution_preferences(
                db, user.id, agent_id, current_directory,
            )
        if selected_new_agent and not apply_project_defaults:
            item.computer_directories = remember_computer_directory(
                item.computer_directories, item.preferred_execution_agent_id, previous_directory,
            )
        # Selecting where tools run does not reassign the session's Git checkout.
        item.preferred_execution_agent_id = agent_id
        if switch_workspace:
            item.workspace_mode = "local"
            item.coding_workspace = _local_project_binding(item, target_project)
        elif (item.coding_workspace or {}).get("pendingWorktree") and (selected_new_agent or item.current_directory):
            # An explicit workspace change supersedes the pending choice, never reuse the old path on another computer.
            item.coding_workspace = None
        # A remembered path is not consent to recreate a navigation grant.
        if not restored_directory:
            await add_directory_grant(
                db,
                item.id,
                agent_id,
                item.current_directory,
                directory_policy,
                item.agent_profile_id,
                (
                    effective_model_trust(provider, model).value
                    if model is not None and provider is not None
                    else None
                ),
            )
    storage = storage_factory()
    move_receipt: SessionMoveReceipt | None = None

    async def restore_storage() -> None:
        nonlocal move_receipt
        if move_receipt is None:
            return
        receipt, move_receipt = move_receipt, None
        try:
            await asyncio.to_thread(storage.rollback_session_move, receipt)
        except BaseException:
            logger.exception("Session storage could not be restored after project move")

    async def finalize_storage() -> None:
        nonlocal move_receipt
        if move_receipt is None:
            return
        receipt, move_receipt = move_receipt, None
        try:
            await asyncio.to_thread(storage.finalize_session_move, receipt)
        except BaseException:
            logger.exception("Session storage move could not be finalized")

    async def resolve_storage_after_commit_error() -> None:
        nonlocal move_receipt
        await db.rollback()
        if move_receipt is None:
            return
        receipt, move_receipt = move_receipt, None
        try:
            row = (
                await db.execute(
                    select(ChatSession.project_id)
                    .where(ChatSession.id == item.id)
                    .with_for_update()
                )
            ).one_or_none()
            persisted_project_id = row[0] if row is not None else None
        except BaseException:
            try:
                await db.rollback()
            except BaseException:
                logger.exception("Database rollback failed while resolving session move")
            await asyncio.to_thread(storage.abandon_session_move, receipt)
            logger.exception(
                "Session storage move outcome remains journaled after commit failure"
            )
            return
        try:
            if row is not None and persisted_project_id == receipt.source_project_id:
                await asyncio.to_thread(storage.rollback_session_move, receipt)
            else:
                await asyncio.to_thread(storage.finalize_session_move, receipt)
        except BaseException:
            logger.exception("Session storage move could not be reconciled after commit failure")
        finally:
            await db.rollback()

    commit_task: asyncio.Task[None] | None = None
    try:
        if new_project_name is not None:
            db.add(target_project)
            await db.flush()
        if create_worktree:
            from mato_loop_backend.sessions.coding import (
                grant_session_workspace,
                persist_worktree_warning,
                select_session_workspace,
            )

            item.preferred_execution_agent_id = payload.preferred_execution_agent_id
            item.coding_workspace = None
            # Retry in the destination without ever reusing the source project's worktree.
            worktree_id = uuid5(item.id, f"move-worktree:{target_project_id}:{payload.current_directory}")
            policy = await select_session_workspace(db, item, target_project, create=True, worktree_id=worktree_id)
            await persist_worktree_warning(db, item)
            await grant_session_workspace(db, item, policy)
        if target_project_id != source_project_id:
            stage_task = asyncio.create_task(
                asyncio.to_thread(
                    storage.stage_session_move,
                    item.id,
                    source_project_id,
                    target_project_id,
                )
            )
            try:
                move_receipt = await asyncio.shield(stage_task)
            except asyncio.CancelledError:
                move_receipt = await stage_task
                raise
            item.project_id = target_project_id
        await db.flush()
        await db.refresh(item)
        if "control_center" in fields and payload.browser_tab_action == "remove":
            await delete_session_browser_data(db, item, required=False)
        for settings_run_id in active_run_ids:
            active_task = AgentRuntime._tasks.get(settings_run_id)
            if original_settings is not None and active_task is not None and not active_task.done():
                AgentRuntime._session_settings.setdefault(settings_run_id, original_settings)
        commit_task = asyncio.create_task(db.commit())
        await asyncio.shield(commit_task)
        await finalize_storage()
    except asyncio.CancelledError:
        if commit_task is None:
            await db.rollback()
            await restore_storage()
            raise
        try:
            await commit_task
        except BaseException:
            await resolve_storage_after_commit_error()
        else:
            await finalize_storage()
        raise
    except SessionStorageError as exc:
        await db.rollback()
        await restore_storage()
        if exc.code == "file.pathAlreadyExists":
            raise SessionServiceError(409, exc.code) from exc
        if exc.code == "file.userQuotaExceeded":
            raise SessionServiceError(507, exc.code) from exc
        raise SessionServiceError(500, "session.storageUnavailable") from exc
    except OSError as exc:
        await db.rollback()
        await restore_storage()
        raise SessionServiceError(500, "session.storageUnavailable") from exc
    except BaseException:
        if commit_task is None:
            await db.rollback()
            await restore_storage()
        else:
            await resolve_storage_after_commit_error()
        raise
    return await session_serializer(db, item)


async def session_delete_impact(
    session_id: UUID,
    user_id: UUID,
    db: AsyncSession,
    *,
    owned_session_query,
) -> dict[str, Any]:
    from mato_loop_backend.sessions.coding import (
        scheduled_worktree_is_missing,
        session_worktree,
        sessions_in_worktree,
        worktree_registration,
        worktree_removal_token,
    )

    item = await owned_session_query(db, session_id, user_id)
    if item is None:
        raise SessionServiceError(404, "session.notFound")
    linked = list(
        (
            await db.scalars(
                select(Automation).where(
                    Automation.user_id == user_id,
                    Automation.execution_session_id == session_id,
                )
            )
        ).all()
    )
    deleted_session_ids = [
        session_id,
        *(child_id for child_id, _ in await descendant_sessions(db, [session_id])),
    ]
    scheduled = item.trash_worktree_removal
    impact = {
        "automationCount": len(linked),
        "requiredAutomationCount": len(linked),
        "automationImpact": automation_impact_token(linked),
        "hasWorktree": bool(scheduled) or (item.coding_workspace or {}).get("mode") == "worktree",
        "worktree": {"path": scheduled["path"], "scheduled": True,
                     "removalError": {"code": "git.worktreeChanged"}} if scheduled else None,
        "fileReferenceCount": await _external_file_reference_count_for_roots(
            db, deleted_session_ids,
        ),
    }
    try:
        async with asyncio.timeout(3):
            if scheduled and await scheduled_worktree_is_missing(db, item, scheduled):
                impact.update(hasWorktree=False, worktree=None)
                return impact
            info = await session_worktree(db, item, check_removal=True)
            if info is not None:
                affected = await sessions_in_worktree(db, user_id, item.preferred_execution_agent_id, info.repository)
                error = info.removal_error if info.removal_checked else {"code": "executionAgent.updateRequired"}
                registered_at = await worktree_registration(db, item, info)
                token = worktree_removal_token(item, info, affected, registered_at)
                if scheduled and scheduled["impact"] != token:
                    error = {"code": "git.worktreeChanged"}
                impact["worktree"] = {"path": scheduled["path"] if scheduled else info.repository,
                                     "impact": token, "removalError": error,
                                     **({"scheduled": True} if scheduled else {}),
                                     "sessions": [{"id": str(other.id), "title": other.title} for other in affected if other.id not in deleted_session_ids]}
    except (SessionServiceError, TimeoutError) as exc:
        # Session-only deletion must not depend on optional computer discovery.
        if scheduled:
            impact["worktree"]["removalError"] = {
                "code": exc.code if isinstance(exc, SessionServiceError) else "executionAgent.unavailable",
            }
    return impact


async def _external_file_reference_count_for_roots(
    db: AsyncSession, session_ids: list[UUID]
) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(MessageAttachment)
            .join(Message, Message.id == MessageAttachment.message_id)
            .where(
                MessageAttachment.file_root_id.in_(session_ids),
                Message.session_id.not_in(session_ids),
            )
        )
        or 0
    )


async def _ensure_session_move_has_no_external_file_references(
    db: AsyncSession, session_id: UUID
) -> None:
    count = int(
        await db.scalar(
            select(func.count())
            .select_from(MessageAttachment)
            .join(Message, Message.id == MessageAttachment.message_id)
            .where(
                or_(
                    and_(
                        MessageAttachment.file_root_id == session_id,
                        Message.session_id != session_id,
                    ),
                    and_(
                        Message.session_id == session_id,
                        MessageAttachment.file_root_id.is_not(None),
                        MessageAttachment.file_root_id != session_id,
                    ),
                )
            )
        )
        or 0
    )
    if count:
        raise SessionServiceError(
            409, "session.filesReferenced", params={"referenceCount": count}
        )


async def delete_session(
    session_id: UUID,
    user_id: UUID,
    db: AsyncSession,
    *,
    automation_mode: Literal["unlink", "deleteAutomations"] | None,
    automation_impact: str | None,
    storage_factory,
    owned_session_query,
    worktree_impact: str | None = None,
    keep_worktree: bool = False,
    expired_only: bool = False,
) -> None:
    from mato_loop_backend.execution import shell_jobs
    from mato_loop_backend.voice.admission import active_connection

    item = await db.scalar(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.user_id == user_id,
            ChatSession.session_type == "chat",
        )
    )
    if item is None:
        raise SessionServiceError(404, "session.notFound")
    if item.parent_session_id is not None:
        raise SessionServiceError(403, "session.readOnly")
    if expired_only and (item.delete_at is None or item.delete_at > datetime.now(UTC)):
        return

    if await active_connection(db, session_id):
        raise SessionServiceError(409, "voice.busy")
    initial_descendants = await descendant_sessions(db, [session_id])
    initial_reference_count = await _external_file_reference_count_for_roots(
        db, [session_id, *(child_id for child_id, _ in initial_descendants)]
    )
    if initial_reference_count:
        raise SessionServiceError(
            409,
            "session.filesReferenced",
            params={"referenceCount": initial_reference_count},
        )
    linked_automations = list(
        (
            await db.scalars(
                select(Automation).where(
                    Automation.user_id == user_id,
                    Automation.execution_session_id == session_id,
                )
            )
        ).all()
    )
    required_count = len(linked_automations)
    if automation_mode is not None and automation_impact != automation_impact_token(
        linked_automations
    ):
        raise SessionServiceError(409, "session.automationImpactChanged")
    if required_count and automation_mode != "deleteAutomations":
        raise SessionServiceError(
            409,
            "session.automationOutputRequired",
            params={
                "automationCount": required_count,
                "totalAutomationCount": len(linked_automations),
            },
        )
    active_runs = list(
        (
            await db.scalars(
                select(AgentRun).where(
                    AgentRun.session_id == session_id,
                    AgentRun.parent_run_id.is_(None),
                    AgentRun.status.in_(ACTIVE_RUN_STATUSES),
                )
            )
        ).all()
    )
    active_run_ids = [run.id for run in active_runs]
    descendant_roots = [session_id]
    if active_run_ids:
        await db.rollback()
        for run_id in active_run_ids:
            await AgentRuntime.cancel_and_wait(run_id)
    await db.rollback()
    for root_id in descendant_roots:
        await AgentRuntime.cancel_descendants(root_id)
    # The pending selection can change while cancellation releases the session lock.
    await db.execute(select(UserAccount.id).where(UserAccount.id == user_id).with_for_update(key_share=True))
    linked_automations = list(
        (
            await db.scalars(
                select(Automation)
                .where(
                    Automation.user_id == user_id,
                    Automation.execution_session_id == session_id,
                )
                .with_for_update()
            )
        ).all()
    )
    item = await owned_session_query(db, session_id, user_id, for_update=True)
    if item is None:
        raise SessionServiceError(404, "session.notFound")
    if expired_only and (item.delete_at is None or item.delete_at > datetime.now(UTC)):
        return
    remove_worktree = not keep_worktree and (bool(item.trash_worktree_removal) or worktree_impact is not None)
    if await active_connection(db, session_id):
        raise SessionServiceError(409, "voice.busy")
    linked_automations = list(
        (
            await db.scalars(
                select(Automation)
                .where(
                    Automation.user_id == user_id,
                    Automation.execution_session_id == session_id,
                )
                .with_for_update()
            )
        ).all()
    )
    required_count = len(linked_automations)
    if automation_mode is not None and automation_impact != automation_impact_token(
        linked_automations
    ):
        raise SessionServiceError(409, "session.automationImpactChanged")
    if required_count and automation_mode != "deleteAutomations":
        raise SessionServiceError(
            409,
            "session.automationOutputRequired",
            params={
                "automationCount": required_count,
                "totalAutomationCount": len(linked_automations),
            },
        )
    if automation_mode == "deleteAutomations" and linked_automations:
        late_agent_run_ids = list(
            (
                await db.scalars(
                    select(AgentRun.id)
                    .join(AutomationRun, AutomationRun.agent_run_id == AgentRun.id)
                    .where(
                        AutomationRun.automation_id.in_(
                            [automation.id for automation in linked_automations]
                        ),
                        AgentRun.status.in_(ACTIVE_RUN_STATUSES),
                    )
                )
            ).all()
        )
        if late_agent_run_ids:
            await db.rollback()
            for run_id in late_agent_run_ids:
                await AgentRuntime.cancel_and_wait(run_id)
            return await delete_session(
                session_id,
                user_id,
                db,
                automation_mode=automation_mode,
                automation_impact=automation_impact,
                storage_factory=storage_factory,
                owned_session_query=owned_session_query,
                worktree_impact=worktree_impact,
                keep_worktree=keep_worktree,
                expired_only=expired_only,
            )
    session_storage = storage_factory()
    storage_sessions = [
        (session_id, item.project_id),
    ]
    storage_sessions.extend(
        await descendant_sessions(db, [storage_id for storage_id, _ in storage_sessions])
    )
    storage_session_ids = [storage_id for storage_id, _ in storage_sessions]
    await db.execute(
        select(ChatSession.id)
        .where(ChatSession.id.in_(storage_session_ids))
        .with_for_update()
    )
    reference_count = await _external_file_reference_count_for_roots(
        db, storage_session_ids
    )
    if reference_count:
        raise SessionServiceError(
            409,
            "session.filesReferenced",
            params={"referenceCount": reference_count},
        )
    if (await db.scalars(
        select(AgentRun.id).where(
            AgentRun.session_id.in_(storage_session_ids),
            AgentRun.status.in_(ACTIVE_RUN_STATUSES),
        ).limit(1)
    )).all():
        raise SessionServiceError(409, "session.runAlreadyActive")
    if not await shell_jobs.stop_scope(user_id, storage_session_ids):
        raise SessionServiceError(409, "process.outcomeUnknown")
    trashed_trees = []
    try:
        for storage_session_id, project_id in storage_sessions:
            trashed_trees.append(
                await asyncio.to_thread(
                    session_storage.trash_session, storage_session_id, project_id
                )
            )
    except (OSError, SessionStorageError) as exc:
        for (storage_session_id, project_id), trashed in zip(
            storage_sessions, trashed_trees, strict=False
        ):
            if trashed is not None:
                try:
                    await asyncio.to_thread(
                        session_storage.restore_session,
                        storage_session_id,
                        trashed,
                        project_id,
                    )
                except Exception:
                    logger.exception("Partially trashed session storage could not be restored")
        logger.exception("Session storage could not be moved to trash")
        raise SessionServiceError(500, "session.storageUnavailable") from exc

    async def restore_tree() -> None:
        for (storage_session_id, project_id), trashed in zip(
            storage_sessions, trashed_trees, strict=False
        ):
            if trashed is None:
                continue
            try:
                await asyncio.to_thread(
                    session_storage.restore_session,
                    storage_session_id,
                    trashed,
                    project_id,
                )
            except Exception:
                logger.exception("Session storage could not be restored after database failure")

    async def purge_tree() -> None:
        await asyncio.to_thread(session_storage.forget_sessions, storage_session_ids)
        for trashed in trashed_trees:
            try:
                await asyncio.to_thread(session_storage.purge_trashed, trashed)
            except Exception:
                logger.exception("Deleted session storage could not be removed from trash")

    commit_task: asyncio.Task[None] | None = None
    try:
        if remove_worktree:
            from mato_loop_backend.sessions.coding import remove_session_worktree

            await remove_session_worktree(db, item, impact=worktree_impact, scheduled=item.trash_worktree_removal)
        for automation in linked_automations:
            if automation_mode == "deleteAutomations":
                await db.delete(automation)
        if automation_mode == "deleteAutomations":
            await db.flush()
        from mato_loop_backend.assistant import clear_assistant_binding

        await clear_assistant_binding(db, user_id, session_ids=[session_id])
        await db.delete(item)
        commit_task = asyncio.create_task(db.commit())
        await asyncio.shield(commit_task)
    except asyncio.CancelledError:
        if commit_task is None:
            await db.rollback()
            await restore_tree()
            raise
        try:
            await commit_task
        except BaseException:
            await db.rollback()
            await restore_tree()
        else:
            clear_session_state(storage_session_ids)
            await purge_tree()
        raise
    except BaseException:
        await db.rollback()
        await restore_tree()
        raise
    clear_session_state(storage_session_ids)
    await purge_tree()

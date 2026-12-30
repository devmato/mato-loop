from __future__ import annotations

import asyncio
import json
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import mato_loop_backend.agent.run_support as agent_run_support
from mato_loop_backend.agent.activity import run_activity_label
from mato_loop_backend.agent.history_loading import load_records
from mato_loop_backend.agent.interaction_context import PairedRecords, ToolPairs
from mato_loop_backend.agent.noninteractive import NoninteractiveRun, noninteractive_policy
from mato_loop_backend.agent.run_contracts import (
    AgentRunError,
    ApprovalResolution,
    _VisibleResponse,
    ensure_run_access,
)
from mato_loop_backend.agent.run_support import (
    logger,
)
from mato_loop_backend.agent.run_timing import run_timing_payload, transition_run_status
from mato_loop_backend.agent.session_settings import RunSessionSettings, apply_run_session_settings
from mato_loop_backend.agent.subagents import (
    ceiling_settings,
    delegation_snapshot,
    input_file_binding,
    integration_ceiling_ids,
    permission_origin,
    session_write_paths_ceiling,
    temporary_files_ceiling,
)
from mato_loop_backend.agent.summarization import summarize
from mato_loop_backend.agent.title_generation import VOICE_TITLE
from mato_loop_backend.agent.title_generation import initial_session_title as _initial_session_title
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.diagnostics.service import (
    diagnostic_access_active,
    schedule_diagnostic_event,
)
from mato_loop_backend.error_contract import ErrorDescriptor, describe_error, error_payload
from mato_loop_backend.events import run_events
from mato_loop_backend.execution import (
    DirectoryResult,
    ExecutionClient,
    ExecutionClientError,
    execution_agent_connections,
)
from mato_loop_backend.execution.git import GitReviewResponse
from mato_loop_backend.execution.paths import within
from mato_loop_backend.execution.protocol import FILESYSTEM_GREP_OPERATION
from mato_loop_backend.execution.provisioning import ensure_awake, group_allows_computer
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.files.storage import SessionStorageError
from mato_loop_backend.integrations.registry import effective_execution_integration_settings
from mato_loop_backend.media.attachments import (
    AttachmentError,
    AttachmentInput,
    AttachmentService,
)
from mato_loop_backend.memory.episode_indexing import EpisodeIndexService
from mato_loop_backend.message_content import canonical_assistant_content
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    AutomationRun,
    ChatSession,
    ExecutionAgent,
    Message,
    MessageAttachment,
    PermissionGrant,
    QuestionRequest,
    QueuedMessage,
    TitleGenerationStatus,
    UserAccount,
)
from mato_loop_backend.notifications import NotificationService
from mato_loop_backend.permissions.coordinator import approval_coordinator, question_coordinator
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionPolicy,
    PermissionRequest,
    execution_directory_scope,
)
from mato_loop_backend.providers.base import (
    ProviderError,
    ToolCall,
)
from mato_loop_backend.providers.media import MediaService
from mato_loop_backend.sessions.state import is_session_deleted, session_work_blocked
from mato_loop_backend.sessions.trust import handoff_model_binding
from mato_loop_backend.settings import (
    AgentProfileUnavailable,
    AiSettings,
    GeneralSettings,
    InstanceLimits,
    SettingsStore,
    ToolExecutionPolicy,
    apply_session_ai,
    effective_model_pseudonymization,
    effective_model_trust,
    load_agent_profile,
    load_agent_profile_tools,
    load_effective_ai,
    load_effective_integrations,
    load_effective_tools,
)
from mato_loop_backend.settings.effective import (
    filter_agent_profile_integrations,
    session_model_trust,
)
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    INTERACTIVE_PROFILE_ID,
    PLAN_PROFILE_ID,
    AgentProfile,
    IntegrationSettings,
    LlmProviderConfig,
    ModelConfig,
    ToolSettings,
    TrustLevel,
)
from mato_loop_backend.tools.arguments import (
    DELEGATION_TOOLS,
    ProtectedQuestionResolution,
    QuestionRequestArguments,
)
from mato_loop_backend.tools.catalog import (
    tool_registry,
)
from mato_loop_backend.tools.contracts import (
    ToolArgumentsEdited,
    ToolCallSuperseded,
    ToolDefinition,
)
from mato_loop_backend.tools.registry import _tool_available

if TYPE_CHECKING:
    from mato_loop_backend.agent.shell_job_delivery import ShellContinuation


@dataclass(frozen=True)
class _AuthorizationInputs:
    origin_id: UUID
    ceiling: dict[str, Any] | None
    profile_id: UUID | None
    tools: ToolSettings
    profile: AgentProfile
    integrations: IntegrationSettings
    session_write_paths: list[str] | None


async def _wake_run_computer(db: AsyncSession, agent: ExecutionAgent) -> None:
    if not (await SettingsStore.load(db, GeneralSettings)).integrated_computer_enabled:
        raise AgentRunError("executionAgent.unavailable")
    if not await ensure_awake(db, agent):
        raise AgentRunError("session.computerOffline")


class AgentRuntime:
    _tasks: dict[UUID, asyncio.Task[None]] = {}
    _session_settings: dict[UUID, RunSessionSettings] = {}
    _title_tasks: dict[asyncio.Task[None], UUID] = {}
    _title_sources: dict[UUID, UUID] = {}
    _cancellable_runs: set[UUID] = set()
    _user_cancelled_runs: set[UUID] = set()
    _redirected_runs: set[UUID] = set()
    _continuations: dict[UUID, set[asyncio.Event]] = {}
    _pending_continuations: set[UUID] = set()
    _voice_continuations: set[UUID] = set()
    _continuation_wakeups: dict[UUID, asyncio.Event] = {}
    _waiting_interactions: dict[UUID, tuple[UUID | None, asyncio.Future[Any]]] = {}
    _instruction_waits: dict[UUID, asyncio.Event] = {}
    _provider_active_runs: set[UUID] = set()
    _tool_active_runs: set[UUID] = set()
    _interrupted_runs: set[UUID] = set()

    @classmethod
    async def run_noninteractive(
        cls, db: AsyncSession, *, user_id: UUID, content: str, model: ModelConfig,
        provider: LlmProviderConfig, profile_id: UUID, options: NoninteractiveRun,
    ) -> tuple[str, bool]:
        session_id, run_id = uuid4(), uuid4()
        trust = effective_model_trust(provider, model).value
        session = ChatSession(
            id=session_id, user_id=user_id, title="Internal request", session_type="ephemeral",
            title_generation_status="skipped", agent_profile_id=profile_id,
            trust_level=trust, memory_mode="disabled", web_search_policy="disabled",
        )
        run = AgentRun(
            id=run_id, session_id=session_id, status="running", agent_profile_id=profile_id,
            model_config_id=model.id, model_name=model.name or model.model_id, trust_level=trust,
            pseudonymization_enabled=effective_model_pseudonymization(provider, model),
        )
        run._noninteractive = options
        run._noninteractive_incomplete = False
        message = Message(
            id=uuid4(), session_id=session_id, role="user", content=content, trust_level=trust,
        )
        agent_run_support._snapshot_tool_call_limit(message, run.id, options.max_tool_calls)
        try:
            async with asyncio.timeout(options.timeout):
                db.add(session)
                await db.flush()
                db.add_all([run, message])
                await db.flush()
                run.input_message_id = message.id
                await db.commit()
                await cls._execute_loop(db, run)
                result = await db.get(Message, run.result_message_id) if run.result_message_id else None
                if result is None or not result.content.strip():
                    raise AgentRunError("agent.emptyResponse")
                return result.content.strip(), run._noninteractive_incomplete
        finally:
            cleanup = asyncio.create_task(cls.purge_ephemeral(db, user_id, session_id))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
            finally:
                run_events.discard(run_id)

    @staticmethod
    async def purge_ephemeral(db: AsyncSession, user_id: UUID, session_id: UUID) -> None:
        try:
            await db.rollback()
            await db.execute(delete(ChatSession).where(
                ChatSession.id == session_id, ChatSession.user_id == user_id,
                ChatSession.session_type == "ephemeral",
            ))
            await db.commit()
        except SQLAlchemyError as exc:
            logger.error("Could not remove internal session %s: %s", session_id, type(exc).__name__)
            raise

    @staticmethod
    async def _ensure_user_active(
        db: AsyncSession, user_id: UUID, *, for_update: bool = False
    ) -> None:
        statement = select(UserAccount.is_active).where(UserAccount.id == user_id)
        if for_update:
            # Admission must serialize without blocking foreign-key inserts for personal settings.
            statement = statement.with_for_update(key_share=True)
        active = await db.scalar(statement)
        if active is False or active is None:
            raise AgentRunError("auth.accountDisabled")

    @classmethod
    async def run_voice(cls, db: AsyncSession, run: AgentRun, voice) -> None:
        """The connection owns this task and its lifetime, not the work scheduler."""
        task = asyncio.current_task()
        if task is None or run.id in cls._tasks:
            raise AgentRunError('session.runAlreadyActive')
        run_id = run.id
        run._voice = voice
        cls._tasks[run_id] = task
        cls._cancellable_runs.add(run_id)
        try:
            await cls._execute_loop(db, run)
        finally:
            cls._tasks.pop(run_id, None)
            cls._forget_execution(run_id)
            run_events.discard(run_id)

    @classmethod
    def _schedule_run(cls, run: AgentRun, *, accepted: asyncio.Event | None = None) -> asyncio.Task[None]:
        run_id = run.id
        existing = cls._tasks.get(run_id)
        if existing is not None and not existing.done():
            return existing
        if accepted is None:
            task = asyncio.create_task(cls._run(run_id))
        else:
            async def execute_after_acceptance() -> None:
                await accepted.wait()
                await cls._run(run_id)

            task = asyncio.create_task(execute_after_acceptance())
        cls._tasks[run_id] = task

        def forget_run(_task: asyncio.Task[None]) -> None:
            cls._tasks.pop(run_id, None)
            cls._session_settings.pop(run_id, None)
            cls._title_sources.pop(run_id, None)

        task.add_done_callback(forget_run)
        return task

    @classmethod
    def _dispatch_accepted_run(
        cls, run: AgentRun, chat_session: ChatSession, title_message_id: UUID | None,
        accepted: asyncio.Event | None,
    ) -> None:
        run_task = cls._schedule_run(run, accepted=accepted) if accepted is not None else cls._schedule_run(run)
        if title_message_id is not None:
            cls._title_sources[run.id] = title_message_id
            title_task = asyncio.create_task(
                cls._generate_title(
                    run.id, chat_session.id, title_message_id, chat_session.title, after=run_task,
                )
            )
            cls._title_tasks[title_task] = chat_session.user_id
            title_task.add_done_callback(lambda task: cls._title_tasks.pop(task, None))

    @classmethod
    async def start(
        cls,
        db: AsyncSession,
        chat_session: ChatSession,
        content: str,
        *,
        run_id: UUID | None = None,
        queued_message: QueuedMessage | None = None,
        voice_connection_id: UUID | None = None,
        voice_transcript: bool = False,
        voice_context: list[dict[str, str]] | None = None,
        attachments: list[AttachmentInput] | None = None,
        automation_run: AutomationRun | None = None,
        model_id_override: UUID | None = None,
        agent_profile_id_override: UUID | None = None,
        active_file: dict[str, Any] | None = None,
        source_type: str = "app",
        source_provider: str | None = None,
        source_endpoint_id: UUID | None = None,
        message_source: str | None = None,
        siri_reply: str | None = None,
        ios_origin: bool = False,
        handoff_source_id: UUID | None = None,
        expected_handoff_model: list[str] | None = None,
        command_context_snapshot: dict | None = None,
        shell_continuation: ShellContinuation | None = None,
        prepared_session_ai: AiSettings | None = None,
        after_acceptance: Callable[[Callable[[], Awaitable[None]]], None] | None = None,
    ) -> AgentRun:
        if (source_type, source_provider, source_endpoint_id) != ("app", None, None) and (
            source_type != "endpoint"
            or not source_provider
            or source_endpoint_id is None
        ):
            raise ValueError("invalid message source")
        await db.execute(select(UserAccount.id).where(UserAccount.id == chat_session.user_id).with_for_update(key_share=True))
        locked_session = await db.scalar(
            select(ChatSession)
            .where(ChatSession.id == chat_session.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        # Temporary sessions are internal; no visible client may start interactive runs in them yet.
        if locked_session is None or locked_session.session_type == "ephemeral":
            raise AgentRunError("session.notFound")
        chat_session = locked_session
        from mato_loop_backend.voice.admission import (
            active_connection,
            active_session_task,
            voice_start_pending,
        )

        connection = await active_connection(db, chat_session.id)
        if queued_message is not None:
            from mato_loop_backend.sessions.message_queue import consume_head
            from mato_loop_backend.voice.delegation import reconcile

            # A queued user message is not a new voice command. Observe its ordinary
            # run, but never overtake a spoken task between reservation and start.
            if (voice_connection_id is not None or automation_run is not None or shell_continuation is not None
                    or (connection and connection.status != "active")
                    or await db.scalar(select(voice_start_pending(chat_session.id)))):
                raise AgentRunError("voice.busy")
            if connection:
                await reconcile(db, user_id=chat_session.user_id, session_id=chat_session.id, commit=False)
                if await active_session_task(db, chat_session):
                    raise AgentRunError("voice.busy")
            await consume_head(db, chat_session, queued_message, run_id, content, agent_profile_id_override)
            voice_context = queued_message.payload.get('_voice_context') if voice_transcript else None
        elif voice_connection_id is not None:
            from uuid import uuid5

            if connection is None or connection.id != voice_connection_id or connection.status != "active":
                raise AgentRunError("voice.notActive")
            task = await active_session_task(db, chat_session)
            if automation_run is not None or task is None or uuid5(task.id, "run") != run_id:
                raise AgentRunError("voice.busy")
        elif connection and shell_continuation is None:
            # Recheck after locking the chat: a voice reservation may have
            # committed since the scheduler's candidate selection.
            if automation_run is None or await db.scalar(select(voice_start_pending(chat_session.id))):
                raise AgentRunError("voice.busy")
        if blocked := await session_work_blocked(db, chat_session):
            raise AgentRunError(blocked)
        from mato_loop_backend.agent.session_execution import parked_runs

        bypass = parked_runs() if automation_run is not None else ()
        active_run = await db.scalar(
            select(AgentRun.id).where(
                AgentRun.session_id == chat_session.id,
                AgentRun.parent_run_id.is_(None),
                AgentRun.status.in_(("queued", "running", "waiting_approval", "waiting_input")),
                AgentRun.id.not_in(bypass),
            )
        )
        if active_run is not None:
            raise AgentRunError("session.runAlreadyActive")
        from mato_loop_backend.sessions.commands import (
            command_profile_id,
            parse_command,
            prepare_command,
        )
        from mato_loop_backend.sessions.service import SessionServiceError

        await cls._ensure_user_active(db, chat_session.user_id, for_update=True)
        await ensure_run_access(db, chat_session, automation_run is not None)
        selected_command = parse_command(content) if shell_continuation is None else None
        command_data = None
        if selected_command is not None:
            try:
                command_data = await prepare_command(
                    db, chat_session, selected_command, content,
                    agent_profile_id=agent_profile_id_override or chat_session.agent_profile_id,
                )
            except SessionServiceError as exc:
                raise AgentRunError(exc.code, params=exc.params) from exc
            agent_profile_id_override = command_profile_id(
                selected_command, agent_profile_id_override or chat_session.agent_profile_id,
            )
        if command_context_snapshot is not None:
            from mato_loop_backend.sessions.command_contracts import command_context
            from mato_loop_backend.sessions.git_commands import validate_git_context

            try:
                validate_git_context(command_context_snapshot, command_context(command_data or {}))
            except SessionServiceError as exc:
                raise AgentRunError(exc.code, params=exc.params) from exc
        profile_id = agent_profile_id_override or chat_session.agent_profile_id
        from mato_loop_backend.settings.effective import session_agent_allowed

        if not session_agent_allowed(chat_session, profile_id):
            raise AgentRunError("agentProfile.selectedUnavailable")
        try:
            profile = await load_agent_profile(
                db, chat_session.user_id, profile_id
            )
        except AgentProfileUnavailable as exc:
            raise AgentRunError("agentProfile.selectedUnavailable") from exc
        if not profile.enabled:
            raise AgentRunError("agentProfile.selectedUnavailable")
        if prepared_session_ai is not None:
            ai_settings = prepared_session_ai
        else:
            settings = await load_effective_ai(db, chat_session.user_id)
            switching = (agent_profile_id_override is not None and profile_id != chat_session.agent_profile_id
                         and model_id_override is None and automation_run is None)
            ai_settings = apply_session_ai(
                settings, chat_session, profile.id, previous=session_model_trust(settings, chat_session) if switching else None,
            )
        model_id = model_id_override or ai_settings.default_model_id
        if model_id_override is None and ai_settings._model_selection_error:
            raise AgentRunError(ai_settings._model_selection_error)
        model = agent_run_support._model_for_id(ai_settings, model_id)
        provider = agent_run_support._provider_for_model(ai_settings, model) if model is not None else None
        trust_level = effective_model_trust(provider, model) if provider and model else TrustLevel.PUBLIC
        if message_source == "sessionHandoff" and (handoff_source_id is None or expected_handoff_model is None):
            raise AgentRunError("session.queueContextChanged")
        if expected_handoff_model is not None:
            if handoff_model_binding(model, provider) != expected_handoff_model:
                raise AgentRunError("session.queueContextChanged")
        if model is None or provider is None:
            raise AgentRunError("session.modelUnavailable")
        if not model.supports_tools:
            raise AgentRunError("session.modelToolsUnavailable")
        if (shell_continuation is None and chat_session.trust_level is None
                and not (automation_run is not None and model_id_override is not None)):
            chat_session.trust_level = trust_level.value if provider and model else TrustLevel.PRIVATE.value
        pseudonymization_enabled = (
            provider is not None and model is not None
            and effective_model_pseudonymization(provider, model)
        )
        execution_agent = None
        snapshot = None
        if chat_session.preferred_execution_agent_id is not None:
            execution_agent = await db.scalar(select(ExecutionAgent).where(
                ExecutionAgent.id == chat_session.preferred_execution_agent_id,
                ExecutionAgent.user_id == chat_session.user_id,
            ))
            if execution_agent is None:
                raise AgentRunError("executionAgent.unavailable")
            if not await group_allows_computer(db, execution_agent):
                raise AgentRunError("executionAgent.disabled")
            if execution_agent.revoked_at is None:
                # Shell delivery preflights before commit. Wake before the new run's
                # foreign key can block registration and before checking the binding.
                if shell_continuation is not None and execution_agent.integrated:
                    await _wake_run_computer(db, execution_agent)
                snapshot = execution_agent_connections.snapshot(execution_agent.id)
        if agent_profile_id_override is not None and profile_id != chat_session.agent_profile_id:
            await db.execute(
                delete(PermissionGrant).where(PermissionGrant.session_id == chat_session.id)
            )
            chat_session.agent_profile_id = profile_id
        run_id = run_id or uuid4()
        run = AgentRun(
            id=run_id,
            session_id=chat_session.id,
            automation_origin=automation_run is not None,
            agent_profile_id=profile_id,
            status="queued",
            model_config_id=model_id,
            model_name=(model.name or model.model_id) if model is not None else None,
            trust_level=trust_level.value,
            pseudonymization_enabled=pseudonymization_enabled,
            execution_agent_id=(execution_agent.id if execution_agent else None),
            execution_agent_revision=(execution_agent.revision if execution_agent else None),
            current_directory_snapshot=chat_session.current_directory,
            execution_operations=sorted(snapshot or ()),
        )
        message = shell_continuation.message(run, chat_session) if shell_continuation else Message(
            session_id=chat_session.id,
            role="user",
            content=content,
            trust_level=trust_level.value,
            provider_data={"_matoloop": {
                "requestId": str(run_id),
                **({"voice": True} if voice_transcript or voice_connection_id is not None else {}),
                **({"voiceContext": voice_context} if (voice_connection_id or queued_message is not None) and voice_context else {}),
                **({"adaptiveBinding": handoff_model_binding(model, provider)} if provider.adapter_type == "adaptive" else {}),
                **({"siriReply": siri_reply} if siri_reply is not None else {}),
                **({"iosOrigin": True} if ios_origin else {}),
                "executionAgentId": str(execution_agent.id) if execution_agent else None,
                **({"codingCommand": command_data} if command_data else {}),
                **({"source": {"type": message_source, **(
                    {"sessionId": str(handoff_source_id)} if handoff_source_id is not None else {}
                )}} if message_source else {}),
                **({"source": {
                    "type": "automationRun", "automationId": str(automation_run.automation_id),
                    "runId": str(automation_run.id), "trigger": automation_run.trigger,
                    "automationName": automation_run.definition_snapshot.get("name"),
                    "notificationMode": automation_run.definition_snapshot.get("notificationMode", "agent"),
                }} if automation_run is not None else {}),
                **({"activeFile": active_file} if active_file is not None else {}),
            }},
            source_type=source_type,
            source_provider=source_provider,
            source_endpoint_id=source_endpoint_id,
        )
        agent_run_support._snapshot_tool_call_limit(message, run_id, profile.max_tool_calls if profile is not None else 25)
        db.add_all([message, run])
        generate_title = (shell_continuation is None
                          and chat_session.title_generation_status == TitleGenerationStatus.PENDING.value)
        if generate_title:
            chat_session.title_generation_status = TitleGenerationStatus.RUNNING.value
        created_attachments = []
        attachment_service = AttachmentService(
            settings=await SettingsStore.load(db, InstanceLimits) if attachments else None,
        )

        async def rollback_and_discard() -> None:
            try:
                await db.rollback()
            except BaseException:
                logger.exception("Could not roll back failed attachment transaction")
            for attachment in created_attachments:
                try:
                    await attachment_service.discard(attachment, chat_session.id)
                except BaseException:
                    logger.exception(
                        "Could not discard attachment %s after failed transaction",
                        attachment.id,
                    )

        async def rollback_after_uncertain_commit() -> None:
            try:
                await db.rollback()
            except BaseException:
                logger.exception("Could not roll back uncertain attachment transaction")

        try:
            await cls._ensure_user_active(db, chat_session.user_id, for_update=True)
            await db.flush()
            run.input_message_id = message.id
            if shell_continuation is not None:
                await cls._prepare_run(db, run, keep_transaction=True)
                shell_continuation.validate_workspace(run)
            if connection is not None and (shell_continuation is not None or queued_message is not None):
                from mato_loop_backend.voice.delegation import observe

                await observe(db, chat_session)
            if automation_run is not None:
                automation_run.agent_run_id = run.id
                automation_run.status = "running"
                automation_run.started_at = datetime.now(UTC)
            if shell_continuation is None:
                await EpisodeIndexService.enqueue(db, message)
            for position, attachment in enumerate(attachments or []):
                created_attachments.append(
                    await attachment_service.create_attachment(
                        db,
                        message,
                        attachment.data,
                        attachment.mime_type,
                        kind=attachment.kind,
                        filename=attachment.filename,
                        position=position,
                        metadata=attachment.metadata,
                        category="user_upload",
                    )
                )
            title_message_id = None
            if generate_title:
                # Only reuse a surviving input with text or a non-recording attachment.
                title_message_id = await db.scalar(
                    select(Message.id).join(AgentRun, AgentRun.input_message_id == Message.id).where(
                        AgentRun.session_id == chat_session.id, AgentRun.status == "cancelled",
                        Message.session_id == chat_session.id, Message.role == "user",
                        (Message.content != "") | Message.attachments.any(
                            MessageAttachment.metadata_json["voiceMessage"].as_boolean().is_not(True)
                        ),
                    ).order_by(Message.created_at, Message.id).limit(1)
                ) or message.id
                if title_message_id == message.id and not chat_session.title.startswith("Kopie: "):
                    initial_content = content.strip() or ", ".join(
                        item.filename or "attachment" for item in created_attachments
                        if (item.metadata_json or {}).get("voiceMessage") is not True
                    )
                    chat_session.title = VOICE_TITLE if not initial_content and created_attachments else _initial_session_title(initial_content)
        except BaseException:
            await rollback_and_discard()
            raise
        commit_task = asyncio.get_running_loop().create_task(db.commit())
        cancelled = False
        try:
            await asyncio.shield(commit_task)
        except asyncio.CancelledError:
            try:
                await commit_task
            except BaseException:
                await rollback_after_uncertain_commit()
                raise
            cancelled = True
        except BaseException:
            await rollback_after_uncertain_commit()
            raise
        accepted = None
        if after_acceptance is not None and not cancelled:
            accepted = asyncio.Event()

            async def acknowledge() -> None:
                accepted.set()

            after_acceptance(acknowledge)
        cls._dispatch_accepted_run(run, chat_session, title_message_id, accepted)
        if cancelled:
            raise asyncio.CancelledError
        return run

    @classmethod
    async def retry(
        cls,
        db: AsyncSession,
        chat_session: ChatSession,
        failed_run: AgentRun,
        *,
        before_execution: bool = False,
    ) -> AgentRun:
        if blocked := await session_work_blocked(db, chat_session):
            raise AgentRunError(blocked)
        if failed_run.session_id != chat_session.id or failed_run.status != "failed":
            raise AgentRunError("session.retryUnavailable")
        from mato_loop_backend.agent.shell_job_delivery import is_shell_continuation

        anchor = await db.get(Message, failed_run.input_message_id) if failed_run.input_message_id else None
        if is_shell_continuation(failed_run, anchor):
            # Normal retry would revalidate the earlier user command and replace its history suffix.
            raise AgentRunError("session.retryUnavailable")
        await cls._ensure_user_active(db, chat_session.user_id, for_update=True)
        from mato_loop_backend.sessions.service import SessionServiceError

        ai_settings = apply_session_ai(await load_effective_ai(db, chat_session.user_id), chat_session)
        if before_execution and ai_settings._model_selection_error:
            raise AgentRunError(ai_settings._model_selection_error)
        model_id = ai_settings.default_model_id if before_execution else failed_run.model_config_id
        agent_id = chat_session.preferred_execution_agent_id if before_execution else failed_run.execution_agent_id
        model = agent_run_support._model_for_id(ai_settings, model_id)
        if not before_execution and anchor is not None:
            from mato_loop_backend.agent.adaptive import virtual_model_id, virtual_target

            virtual_id = virtual_model_id((anchor.provider_data or {}).get("_matoloop", {}))
            model = virtual_target(ai_settings, virtual_id, model)
        provider = agent_run_support._provider_for_model(ai_settings, model) if model is not None else None
        if model is None or provider is None:
            raise AgentRunError("session.modelUnavailable")
        if not model.supports_tools:
            raise AgentRunError("session.modelToolsUnavailable")
        snapshot = (
            execution_agent_connections.snapshot(agent_id)
            if agent_id is not None
            else None
        )
        current_directory = chat_session.current_directory
        execution_agent = (
            await db.scalar(
                select(ExecutionAgent).where(
                    ExecutionAgent.id == agent_id,
                    ExecutionAgent.user_id == chat_session.user_id,
                )
            )
            if agent_id is not None
            else None
        )
        if agent_id is not None and execution_agent is None:
            raise AgentRunError("executionAgent.unavailable")
        await ensure_run_access(db, chat_session, failed_run.automation_origin)
        if execution_agent is not None and not await group_allows_computer(db, execution_agent):
            raise AgentRunError("executionAgent.disabled")
        if execution_agent is not None and execution_agent.revoked_at is not None:
            snapshot = None
        run = AgentRun(
            id=uuid4(),
            session_id=chat_session.id,
            automation_origin=bool(failed_run.automation_origin),
            agent_profile_id=chat_session.agent_profile_id,
            input_message_id=failed_run.input_message_id,
            status="queued",
            model_config_id=model_id,
            model_name=(model.name or model.model_id) if before_execution and model else failed_run.model_name,
            trust_level=effective_model_trust(provider, model).value,
            pseudonymization_enabled=effective_model_pseudonymization(provider, model),
            execution_agent_id=agent_id,
            execution_agent_revision=execution_agent.revision if before_execution and execution_agent else failed_run.execution_agent_revision,
            current_directory_snapshot=current_directory,
            execution_operations=sorted(snapshot) if snapshot is not None else [],
        )
        commit_task: asyncio.Task[None] | None = None
        try:
            await cls._ensure_user_active(db, chat_session.user_id, for_update=True)
            try:
                profile = (
                    await load_agent_profile(db, chat_session.user_id, run.agent_profile_id)
                    if run.agent_profile_id is not None else None
                )
            except AgentProfileUnavailable as exc:
                raise AgentRunError("agentProfile.selectedUnavailable") from exc
            if profile is not None and not profile.enabled:
                raise AgentRunError("agentProfile.selectedUnavailable")
            input_message = await cls._input_message(db, run)
            if input_message is None:
                raise AgentRunError("session.retryUnavailable")
            metadata = (input_message.provider_data or {}).get("_matoloop", {})
            from mato_loop_backend.sessions.command_contracts import command_context
            from mato_loop_backend.sessions.commands import parse_command, prepare_command

            saved_command = metadata.get("codingCommand")
            try:
                if parse_command(input_message.content) is not None and not isinstance(saved_command, dict):
                    raise SessionServiceError(409, "git.worktreeChanged")
                if isinstance(saved_command, dict):
                    if agent_id != failed_run.execution_agent_id or current_directory != failed_run.current_directory_snapshot:
                        raise SessionServiceError(409, "git.worktreeChanged")
                    selected_command = parse_command("/" + saved_command["name"])
                    if selected_command is None:
                        raise SessionServiceError(409, "git.worktreeChanged")
                    fresh_command = await prepare_command(
                        db, chat_session, selected_command, input_message.content,
                        agent_profile_id=run.agent_profile_id,
                    )
                    saved_context = command_context(saved_command)
                    if not saved_context or any(fresh_command["context"].get(key) != value
                                                for key, value in saved_context.items()):
                        raise SessionServiceError(409, "git.worktreeChanged")
                    saved_command = {**saved_command, "name": selected_command.name, "context": fresh_command["context"]}
                    metadata = {**metadata, "codingCommand": saved_command}
                    input_message.provider_data = {**(input_message.provider_data or {}), "_matoloop": metadata}
            except SessionServiceError as exc:
                raise AgentRunError(exc.code, params=exc.params) from exc
            if before_execution and provider.adapter_type == "adaptive":
                metadata = {**metadata, "adaptiveBinding": handoff_model_binding(model, provider)}
                input_message.provider_data = {**(input_message.provider_data or {}), "_matoloop": metadata}
            if not before_execution:
                input_message.provider_data = {
                    **(input_message.provider_data or {}),
                    "_matoloop": {**metadata, "executionStarted": True},
                }
            if "maxToolCalls" in metadata and str(failed_run.id) not in metadata.get("maxToolCallsByRun", {}):
                agent_run_support._snapshot_tool_call_limit(input_message, failed_run.id, metadata["maxToolCalls"])
            agent_run_support._snapshot_tool_call_limit(input_message, run.id, profile.max_tool_calls if profile is not None else 25)
            run.input_message_id = input_message.id
            # Retried Git commands may need to wake the computer before this FK is inserted.
            db.add(run)
            await db.flush()
            commit_task = asyncio.create_task(db.commit())
            await asyncio.shield(commit_task)
        except asyncio.CancelledError:
            if commit_task is None:
                await db.rollback()
                raise
            try:
                await commit_task
            except BaseException:
                await db.rollback()
                raise
            cls._schedule_run(run)
            return run
        except BaseException:
            await db.rollback()
            raise
        cls._schedule_run(run)
        return run

    @classmethod
    def cancel(cls, run_id: UUID, *, redirected: bool = False) -> bool:
        task = cls._tasks.get(run_id)
        if task is None or task.done():
            return False
        cls._user_cancelled_runs.add(run_id)
        if redirected:
            cls._redirected_runs.add(run_id)
        if (
            run_id in cls._cancellable_runs
            and (not redirected or run_id not in cls._tool_active_runs)
            and task.cancelling() == 0
        ):
            task.cancel()
        return True

    @classmethod
    def reserve_continuation(cls, run_id: UUID, *, queued: bool = False) -> asyncio.Event | None:
        task = cls._tasks.get(run_id)
        if task is None or task.done() or run_id in cls._user_cancelled_runs:
            return None
        if queued or run_id in cls._cancellable_runs or run_id in cls._continuations:
            reservation = asyncio.Event()
            cls._continuations.setdefault(run_id, set()).add(reservation)
            return reservation
        return None

    @classmethod
    def finish_continuation(cls, run_id: UUID, reservation: asyncio.Event, *, accepted: bool, voice: bool = False) -> None:
        if accepted:
            if voice and run_id not in cls._pending_continuations:
                cls._voice_continuations.add(run_id)
            elif not voice:
                cls._voice_continuations.discard(run_id)
            cls._pending_continuations.add(run_id)
            cls._continuation_wakeups.setdefault(run_id, asyncio.Event()).set()
            if instruction := cls._instruction_waits.pop(run_id, None):
                instruction.set()
            for waiting_run_id, (parent_run_id, waiter) in tuple(cls._waiting_interactions.items()):
                if voice and parent_run_id == run_id:
                    continue
                if parent_run_id == run_id:
                    cls._instruction_waits.setdefault(waiting_run_id, asyncio.Event())
                if (waiting_run_id == run_id or parent_run_id == run_id) and not waiter.done():
                    waiter.set_result("superseded")
        cls._continuations.get(run_id, set()).discard(reservation)
        if not cls._continuations.get(run_id):
            cls._continuations.pop(run_id, None)
        reservation.set()
        task = cls._tasks.get(run_id)
        if accepted and run_id in cls._provider_active_runs and task and not task.done() and task.cancelling() == 0:
            task.cancel()

    @classmethod
    async def _await_continuations(cls, run_id: UUID) -> bool:
        if instruction := cls._instruction_waits.get(run_id):
            await instruction.wait()
        reservations = tuple(cls._continuations.get(run_id, ()))
        if reservations:
            await asyncio.gather(*(reservation.wait() for reservation in reservations))
        if run_id in cls._pending_continuations:
            cls._pending_continuations.discard(run_id)
            cls._voice_continuations.discard(run_id)
            if wakeup := cls._continuation_wakeups.get(run_id):
                wakeup.clear()
            return True
        return False

    @classmethod
    async def _apply_continuation_profile(cls, db: AsyncSession, run: AgentRun) -> bool:
        """Apply submitted profile choices only after the previous tool/model segment ends."""
        message = await db.scalar(select(Message).where(
            Message.session_id == run.session_id,
            Message.role == "user",
            Message.provider_data["_matoloop"]["continuationRunId"].as_string() == str(run.id),
            Message.provider_data["_matoloop"]["requestedAgentProfileId"].as_string().is_not(None),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
        if not isinstance(message, Message):
            return False
        profile_id = UUID(message.provider_data["_matoloop"]["requestedAgentProfileId"])
        if profile_id == run.agent_profile_id:
            return False
        session = await db.get(ChatSession, run.session_id, with_for_update=True, populate_existing=True)
        if session is None:
            raise AgentRunError("session.notFound")
        apply_run_session_settings(session, run)
        from mato_loop_backend.settings.effective import session_agent_allowed

        if not session_agent_allowed(session, profile_id):
            raise AgentRunError("agentProfile.selectedUnavailable")
        try:
            profile = await load_agent_profile(db, session.user_id, profile_id)
        except AgentProfileUnavailable as exc:
            raise AgentRunError("agentProfile.selectedUnavailable") from exc
        if not profile.enabled:
            raise AgentRunError("agentProfile.selectedUnavailable")
        ai = apply_session_ai(await load_effective_ai(db, session.user_id), session, profile_id, previous=run.trust_level)
        if ai._model_selection_error:
            raise AgentRunError(ai._model_selection_error)
        model = agent_run_support._model_for_id(ai, ai.default_model_id)
        provider = agent_run_support._provider_for_model(ai, model) if model is not None else None
        if model is None or provider is None:
            raise AgentRunError("session.modelUnavailable")
        if not model.supports_tools:
            raise AgentRunError("session.modelToolsUnavailable")
        input_message = await db.get(Message, run.input_message_id)
        data = input_message.provider_data or {}
        metadata = data.get("_matoloop", {})
        history = dict(metadata.get("agentProfileIdsByRun", {}))
        if provider.adapter_type != "adaptive" and "adaptive" in metadata:
            metadata = {key: value for key, value in metadata.items() if key != "adaptive"}
        history[str(run.id)] = list(dict.fromkeys([
            *history.get(str(run.id), []),
            *([str(run.agent_profile_id)] if run.agent_profile_id else []), str(profile_id),
        ]))
        input_message.provider_data = {**data, "_matoloop": {**metadata, "agentProfileIdsByRun": history}}
        agent_run_support._snapshot_tool_call_limit(input_message, run.id, profile.max_tool_calls)
        run.agent_profile_id = profile_id
        run.model_config_id = model.id
        run.model_name = model.name or model.model_id
        run.trust_level = effective_model_trust(provider, model).value
        run.pseudonymization_enabled = effective_model_pseudonymization(provider, model)
        await cls._prepare_run(db, run, keep_transaction=True)
        await db.execute(delete(PermissionGrant).where(PermissionGrant.session_id == run.session_id))
        await db.refresh(session, attribute_names=["agent_profile_id"])
        session.agent_profile_id = profile_id
        await db.commit()
        await run_events.publish(run.id, {
            "type": "run.profile.updated", "runId": str(run.id),
            "agentProfileId": str(profile_id), "modelName": run.model_name, "sessionTrustLevel": session.trust_level,
        })
        return True

    @classmethod
    async def _resume_continuation(
        cls, db: AsyncSession, run: AgentRun, visible_response: _VisibleResponse
    ) -> None:
        run_id = run.id
        session_id = run.session_id
        await db.rollback()
        await db.refresh(run)
        session = await db.get(ChatSession, session_id)
        if session is not None:
            await db.refresh(session)
        content = canonical_assistant_content(visible_response.content)
        if content or visible_response.reasoning:
            continuation = select(Message.created_at).where(
                Message.session_id == session_id,
                Message.role == "user",
                Message.provider_data["_matoloop"]["continuationRunId"].as_string() == str(run_id),
            )
            if visible_response.user_message_created_at is not None:
                continuation = continuation.where(Message.created_at > visible_response.user_message_created_at)
            received_at = await db.scalar(continuation.order_by(Message.created_at).limit(1))
            assistant = Message(
                session_id=run.session_id,
                role="assistant",
                content=content,
                model_name=run.model_name,
                trust_level=run.trust_level,
                public_reasoning=visible_response.reasoning,
                provider_data=visible_response.partial_provider_data(
                    agent_run_support._run_metadata(run, continuationSegment=True),
                ),
                created_at=(received_at - timedelta(microseconds=1)
                            if isinstance(received_at, datetime) else datetime.now(UTC)),
            )
            db.add(assistant)
            await db.commit()
            await run_events.publish(run_id, {
                "type": "message.completed",
                "message": {
                    "id": str(assistant.id), "role": "assistant", "content": content,
                    "createdAt": assistant.created_at.isoformat(),
                    "modelName": assistant.model_name, "runId": str(run_id),
                    "agentProfileId": str(run.agent_profile_id) if run.agent_profile_id else None,
                    "continuationSegment": True,
                    "reasoning": assistant.public_reasoning,
                },
            })
        else:
            await run_events.publish(run_id, {"type": "message.continued"})
        visible_response.reset()
        await cls._transcribe_continuation_messages(db, run)

    @classmethod
    async def cancel_and_wait(cls, run_id: UUID) -> bool:
        if not cls.cancel(run_id):
            return False
        task = cls._tasks[run_id]
        await asyncio.shield(asyncio.gather(task, return_exceptions=True))
        return True

    @classmethod
    async def cancel_descendants(cls, session_id: UUID) -> None:
        from mato_loop_backend.sessions.cleanup import descendant_sessions

        async with AsyncSessionFactory() as db:
            descendants = await descendant_sessions(db, [session_id])
            if not descendants:
                return
            run_ids = list((await db.scalars(
                select(AgentRun.id).where(
                    AgentRun.session_id.in_([child_id for child_id, _ in descendants]),
                    AgentRun.parent_run_id.is_(None),
                    AgentRun.status.in_(("queued", "running", "waiting_approval", "waiting_input")),
                )
            )).all())
        # Close the read transaction before joining tasks that may need the same rows.
        joined = asyncio.gather(*(cls.cancel_and_wait(run_id) for run_id in run_ids))
        try:
            await asyncio.shield(joined)
        except asyncio.CancelledError:
            await joined
            raise
        async with AsyncSessionFactory() as db:
            for run_id in run_ids:
                run = await db.get(AgentRun, run_id)
                if run is None or run.status not in {"queued", "running", "waiting_approval", "waiting_input"}:
                    continue
                if run.agent_profile_id is None:
                    session = await db.get(ChatSession, run.session_id)
                    if isinstance(session, ChatSession):
                        run.agent_profile_id = session.agent_profile_id
                # An orphaned persisted run is terminalized, never scheduled or replayed.
                await cls._terminalize_incomplete_tool_calls(db, run.session_id, run_id=run.id)
                await cls._finalize_run_files(db, run, tolerate_conflict=True)
                transition_run_status(run, "cancelled")
                run.completed_at = datetime.now(UTC)
                message = cls._interrupted_message(run, _VisibleResponse())
                db.add(message)
                await db.flush()
                run.result_message_id = message.id
                await cls._persist_run_duration(db, run)
                await db.execute(update(ApprovalRequest).where(
                    ApprovalRequest.run_id == run.id, ApprovalRequest.status == "pending"
                ).values(status="expired", resolved_at=datetime.now(UTC)))
                await db.execute(update(QuestionRequest).where(
                    QuestionRequest.run_id == run.id, QuestionRequest.status == "pending"
                ).values(status="expired"))
                await db.commit()
                await run_events.publish(run.id, {
                    "type": "run.cancelled",
                    "runId": str(run.id),
                    "agentProfileId": (
                        str(run.agent_profile_id) if run.agent_profile_id else None
                    ),
                    **run_timing_payload(run),
                })

    @classmethod
    async def cancel_and_wait_user_title_tasks(cls, user_id: UUID) -> bool:
        tasks = [
            task
            for task, owner_id in cls._title_tasks.items()
            if owner_id == user_id and not task.done()
        ]
        for task in tasks:
            if task.cancelling() == 0:
                task.cancel()
        if tasks:
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
        return bool(tasks)

    @classmethod
    async def shutdown(cls) -> None:
        tasks = [
            task
            for task in [*cls._tasks.values(), *cls._title_tasks]
            if not task.done()
        ]
        for run_id, task in tuple(cls._tasks.items()):
            if not task.done():
                cls._interrupted_runs.add(run_id)
                if run_id in cls._cancellable_runs and task.cancelling() == 0:
                    task.cancel()
        for task in cls._title_tasks:
            if task.cancelling() == 0:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    @classmethod
    async def _transcribe_voice_messages(
        cls, db: AsyncSession, run: AgentRun, message_id: UUID | None = None
    ) -> None:
        message_id = message_id or run.input_message_id
        if message_id is None:
            return
        message = await db.scalar(
            select(Message)
            .where(Message.id == message_id)
            .options(selectinload(Message.attachments))
        )
        if message is None or message.role != "user" or message.session_id != run.session_id:
            return
        voices = [
            attachment for attachment in message.attachments
            if attachment.kind == "audio"
            and (attachment.metadata_json or {}).get("voiceMessage") is True
            and not (attachment.metadata_json or {}).get("voiceTranscriptionStatus")
        ]
        if not voices:
            return
        chat_session = await db.get(ChatSession, run.session_id)
        if chat_session is None:
            raise AgentRunError("session.notFound")
        user_id = chat_session.user_id
        service = AttachmentService()
        for attachment in voices:
            await cls._ensure_user_active(db, user_id)
            tools = await load_effective_tools(db, user_id)
            await db.commit()
            text = ""
            status = "unavailable"
            # A marked recording is a user transcription request, like direct dictation.
            # Model-initiated transcription still uses the normal permission loop.
            if tools.tool_availability.get("transcribe_audio", True):
                status = "failed"
                try:
                    audio = await service.read_audio(attachment, run.session_id, current_only=True)
                    result = await MediaService.transcribe_audio(
                        db, audio=audio, language=None,
                        timeout=tools.transcribe_audio.timeout_seconds,
                        user_id=user_id,
                    )
                    text = result.text.strip()
                    if not text or len(message.content) + len(text) + 2 > 200_000:
                        text = ""
                    else:
                        status = "completed"
                except SQLAlchemyError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "Voice transcription failed for attachment %s (%s)",
                        attachment.id, type(exc).__name__,
                    )
            await cls._ensure_user_active(db, user_id, for_update=True)
            provisional_title = None
            if text:
                message.content = "\n\n".join(part for part in (message.content, text) if part)
                if cls._title_sources.get(run.id) == message.id and chat_session.title == VOICE_TITLE:
                    provisional_title = await db.scalar(
                        update(ChatSession).where(
                            ChatSession.id == run.session_id,
                            ChatSession.title == VOICE_TITLE,
                            ChatSession.title_generation_status == TitleGenerationStatus.RUNNING.value,
                        ).values(title=_initial_session_title(message.content)).returning(ChatSession.title)
                    )
                await EpisodeIndexService.enqueue(db, message)
            # Commit the text and terminal status together; run retries never append twice.
            attachment.metadata_json = {
                **attachment.metadata_json, "voiceTranscriptionStatus": status,
            }
            await db.commit()
            await run_events.publish(
                run.id, {"type": "message.updated", "messageId": str(message.id)}
            )
            if provisional_title is not None:
                await run_events.publish(run.id, {
                    "type": "session.title.updated", "sessionId": str(run.session_id),
                    "title": provisional_title, "titleGenerationStatus": TitleGenerationStatus.RUNNING.value,
                })

    @classmethod
    async def _transcribe_continuation_messages(cls, db: AsyncSession, run: AgentRun) -> None:
        message_ids = (await db.scalars(select(Message.id).where(
            Message.session_id == run.session_id,
            Message.role == "user",
            Message.provider_data["_matoloop"]["continuationRunId"].as_string() == str(run.id),
        ))).all()
        for message_id in message_ids:
            await cls._transcribe_voice_messages(db, run, message_id)

    @classmethod
    async def _prepare_run(
        cls, db: AsyncSession, run: AgentRun, *, keep_transaction: bool = False,
        input_message: Message | None = None,
    ) -> Message | None:
        """Check execution prerequisites before any model or tool work."""
        from mato_loop_backend.sessions.command_contracts import command_context
        from mato_loop_backend.sessions.message_queue import follows_project_directory
        from mato_loop_backend.sessions.service import (
            execution_filesystem_policy,
            recover_project_directory,
            resolve_initial_worktree,
        )

        async def load_prerequisites(*, refresh: bool = False):
            session = await db.get(ChatSession, run.session_id, populate_existing=refresh)
            if session is None:
                raise AgentRunError("session.notFound")
            if await is_session_deleted(db, session):
                raise AgentRunError("session.inTrash")
            apply_run_session_settings(session, run)
            try:
                profile = await load_agent_profile(db, session.user_id, run.agent_profile_id or session.agent_profile_id)
            except AgentProfileUnavailable as exc:
                raise AgentRunError("agentProfile.selectedUnavailable") from exc
            if not profile.enabled:
                raise AgentRunError("agentProfile.selectedUnavailable")
            return session, profile

        session, profile = await load_prerequisites()
        notice = None
        if (session.coding_workspace or {}).get("pendingWorktree"):
            if keep_transaction or run.automation_origin or session.parent_session_id is not None:
                raise AgentRunError("git.worktreeRequired")
            notice = await resolve_initial_worktree(db, run, session)
            if notice is None:
                cls._user_cancelled_runs.add(run.id)
                raise asyncio.CancelledError
            session, profile = await load_prerequisites(refresh=True)
        agent = await db.get(ExecutionAgent, run.execution_agent_id) if run.execution_agent_id is not None else None
        if run.execution_agent_id is not None and (agent is None or agent.user_id != session.user_id or agent.revoked_at is not None):
            raise AgentRunError("executionAgent.unavailable")
        if agent is not None and not await group_allows_computer(db, agent):
            raise AgentRunError("executionAgent.disabled")
        if agent is not None and agent.integrated and not keep_transaction:
            await _wake_run_computer(db, agent)
            # Admission may have seen an unpaired computer. Bind the first turn to
            # the registered revision, but retain an existing retry's binding.
            if input_message is not None or run.execution_agent_revision is None:
                run.execution_agent_revision = agent.revision
            run.execution_operations = sorted(execution_agent_connections.snapshot(agent.id) or ())
        base_profile = profile.base_profile_id or profile.id
        needs_workspace = base_profile in {PLAN_PROFILE_ID, BUILD_PROFILE_ID, INTERACTIVE_PROFILE_ID}
        path = run.current_directory_snapshot
        metadata = (input_message.provider_data or {}).get("_matoloop", {}) if input_message else {}
        allow_fallback = (
            notice is None and session.project_id is not None and session.parent_session_id is None and not run.automation_origin
            and input_message is not None and input_message.role == "user" and input_message.source_type == "app"
            and follows_project_directory((metadata.get("source") or {}).get("type"),
                                          command_context(metadata.get("codingCommand") or {}))
        )
        # A plain chat without a computer does not need a workspace.
        if needs_workspace or (agent is not None and (allow_fallback or path and run.execution_operations)):
            if agent is None:
                raise AgentRunError("session.computerRequired")
            agent_id = agent.id
            snapshot = execution_agent_connections.snapshot(agent_id)
            if snapshot is None:
                raise AgentRunError("session.computerOffline")
            required = {"filesystem.resolve"}
            if needs_workspace:
                required.update({"filesystem.read", "filesystem.glob", FILESYSTEM_GREP_OPERATION})
            if base_profile in {BUILD_PROFILE_ID, INTERACTIVE_PROFILE_ID}:
                required.add("filesystem.write")
            if not required.issubset(snapshot):
                raise AgentRunError("session.computerOperationsMissing")
            if not path and not allow_fallback:
                raise AgentRunError("session.directoryRequired")
            if path and execution_filesystem_policy(agent, path) == "deny":
                raise AgentRunError("permission.denied")
            generation = execution_agent_connections.generation(agent_id)
            revision = agent.revision
            if not keep_transaction:
                # The startup transaction only read prerequisites. A continuation
                # profile change instead keeps its writes and permission reset atomic.
                await db.commit()
            client = ExecutionClient(agent_id, snapshot, expected_generation=generation)
            directory = None
            if path is not None:
                try:
                    directory = await client.request("filesystem.resolve", {"path": path}, DirectoryResult)
                except ExecutionClientError as exc:
                    if not allow_fallback or exc.code not in {"file.pathNotFound", "file.directoryNotFound"}:
                        raise AgentRunError("session.directoryUnavailable") from exc
            if directory is None:
                assert allow_fallback and input_message is not None
                notice = await recover_project_directory(db, run, session, input_message, agent, client)
            elif directory.path != path:
                # Session paths are canonical. Never follow a replacement symlink.
                raise AgentRunError("session.workspaceChanged")
            if not keep_transaction:
                session, profile = await load_prerequisites(refresh=True)
                if (profile.base_profile_id or profile.id) != base_profile:
                    raise AgentRunError("agentProfile.selectedUnavailable")
                agent = await db.get(ExecutionAgent, agent_id, populate_existing=True)
                if (agent is None or agent.user_id != session.user_id or agent.revoked_at is not None or agent.revision != revision
                        or execution_agent_connections.generation(agent_id) != generation):
                    raise AgentRunError("executionAgent.unavailable")
            if execution_filesystem_policy(agent, run.current_directory_snapshot) == "deny":
                raise AgentRunError("permission.denied")
            run.execution_operations = sorted(snapshot)
        ai = apply_session_ai(await load_effective_ai(db, session.user_id), session, profile.id)
        model = agent_run_support._model_for_id(ai, run.model_config_id or ai.default_model_id)
        provider = agent_run_support._provider_for_model(ai, model) if model else None
        if model is None or provider is None:
            raise AgentRunError("session.modelUnavailable")
        if not model.supports_tools:
            raise AgentRunError("session.modelToolsUnavailable")
        if provider.adapter_type == "adaptive":
            from mato_loop_backend.agent.adaptive import resolve_adaptive

            anchor = input_message or await cls._input_message(db, run)
            if anchor is None or effective_model_trust(provider, model) != run.trust_level:
                raise AgentRunError("session.queueContextChanged")
            binding = (anchor.provider_data or {}).get("_matoloop", {}).get("adaptiveBinding")
            if not keep_transaction and binding != handoff_model_binding(model, provider):
                raise AgentRunError("session.queueContextChanged")
            await resolve_adaptive(db, session, run, anchor, ai, model, provider, continuation=keep_transaction)
            if not keep_transaction:
                await db.commit()
                await run_events.publish(run.id, {
                    "type": "run.profile.updated", "runId": str(run.id),
                    "agentProfileId": str(profile.id), "modelName": run.model_name,
                })
        return notice

    @classmethod
    async def _run(cls, run_id: UUID) -> None:
        session_id: UUID | None = None
        shell_continuation = False
        try:
            async with AsyncSessionFactory() as db:
                run = await db.get(AgentRun, run_id)
                if (
                    run is None
                    or run.parent_run_id is not None
                    or run.status not in {"queued", "running"}
                ):
                    return
                session_id = run.session_id
                from mato_loop_backend.agent import session_execution
                await db.commit()
                diagnostic_owner = await db.scalar(
                    select(ChatSession.user_id).where(
                        ChatSession.id == session_id,
                        ChatSession.session_type != "ephemeral",
                    )
                )
                diagnostics_active = isinstance(
                    diagnostic_owner, UUID
                ) and await diagnostic_access_active(db, diagnostic_owner)
                run._diagnostics_active = diagnostics_active
                if run.agent_profile_id is None:
                    session = await db.get(ChatSession, session_id)
                    if isinstance(session, ChatSession) and session.agent_profile_id is not None:
                        run.agent_profile_id = session.agent_profile_id
                        await db.commit()
                visible_response = _VisibleResponse()
                run_completed = False
                before_execution = True
                cls._cancellable_runs.add(run_id)
                try:
                    if run_id in cls._user_cancelled_runs:
                        raise asyncio.CancelledError
                    if run_id in cls._interrupted_runs:
                        raise asyncio.CancelledError
                    await session_execution.acquire(run_id, session_id)
                    admitted_at = datetime.now(UTC)
                    queue_ms = (max(0, round((admitted_at - run.created_at).total_seconds() * 1_000))
                                if run.created_at is not None else None)
                    transition_run_status(run, "running", now=admitted_at)
                    await db.commit()
                    if diagnostics_active:
                        schedule_diagnostic_event(
                            diagnostic_owner,
                            "run.started",
                            component="agent",
                            session_id=session_id,
                            run_id=run.id,
                            payload={
                                "queueMs": queue_ms,
                                "modelName": run.model_name,
                                "modelConfigId": str(run.model_config_id)
                                if run.model_config_id
                                else None,
                                "agentProfileId": str(run.agent_profile_id)
                                if run.agent_profile_id
                                else None,
                                "trustLevel": run.trust_level,
                                "executionAgentId": str(run.execution_agent_id)
                                if run.execution_agent_id
                                else None,
                                "currentDirectory": run.current_directory_snapshot,
                            },
                        )
                    await run_events.publish(
                        run_id,
                        {
                            "type": "run.started",
                            "runId": str(run_id),
                            "modelName": run.model_name,
                            "agentProfileId": (
                                str(run.agent_profile_id) if run.agent_profile_id else None
                            ),
                            "createdAt": run.created_at.isoformat() if run.created_at else None,
                            "activityLabel": run_activity_label("preparing_context"),
                            **run_timing_payload(run),
                        },
                    )
                    input_message = await db.get(Message, run.input_message_id) if run.input_message_id else None
                    input_metadata = (input_message.provider_data or {}).get("_matoloop", {}) if isinstance(input_message, Message) else {}
                    from mato_loop_backend.agent.shell_job_delivery import is_shell_continuation

                    shell_continuation = is_shell_continuation(run, input_message)
                    before_execution = not shell_continuation and input_metadata.get("executionStarted") is not True
                    bound_directory = run.current_directory_snapshot
                    notice = await cls._prepare_run(db, run, input_message=input_message if before_execution else None)
                    if shell_continuation and run.current_directory_snapshot != bound_directory:
                        raise AgentRunError("session.queueContextChanged")
                    before_execution = False
                    if isinstance(input_message, Message) and not shell_continuation:
                        input_message.provider_data = {
                            **(input_message.provider_data or {}),
                            "_matoloop": {**(input_message.provider_data or {}).get("_matoloop", {}), "executionStarted": True},
                        }
                        await db.commit()
                    if isinstance(notice, Message):
                        from mato_loop_backend.sessions.serialization import message_payload

                        await run_events.publish(run_id, {
                            "type": "message.completed", "message": message_payload(notice), "workspaceChanged": True,
                        })
                    if not shell_continuation:
                        await cls._transcribe_voice_messages(db, run)
                    await cls._execute_loop(db, run, visible_response)
                    await cls._finalize_run_files(db, run)
                    transition_run_status(run, "completed")
                    run.completed_at = datetime.now(UTC)
                    await cls._persist_run_duration(db, run)
                    if run.result_message_id is not None:
                        result = await db.get(Message, run.result_message_id)
                        if result is not None:
                            await NotificationService.create_for_message(db, result)
                    await db.commit()
                    run_completed = True
                    cls._cancellable_runs.discard(run_id)
                    if diagnostics_active:
                        schedule_diagnostic_event(
                            diagnostic_owner,
                            "run.completed",
                            component="agent",
                            session_id=session_id,
                            run_id=run.id,
                            payload=run_timing_payload(run),
                        )
                    await run_events.publish(
                        run_id,
                        {
                            "type": "run.completed",
                            "runId": str(run_id),
                            "agentProfileId": (
                                str(run.agent_profile_id) if run.agent_profile_id else None
                            ),
                            **run_timing_payload(run),
                        },
                    )
                    await NotificationService.deliver_message_after_commit(run.result_message_id)
                except asyncio.CancelledError:
                    if run_completed:
                        raise
                    user_cancelled = run_id in cls._user_cancelled_runs
                    await db.rollback()
                    if user_cancelled:
                        from mato_loop_backend.execution.shell_jobs import stop_run

                        await stop_run(session_id, run_id)
                    await cls._terminalize_incomplete_tool_calls(db, session_id, run_id=run_id)
                    cancelled_run = await db.get(AgentRun, run_id)
                    interrupted_message = None
                    error_message = None
                    restart_error = None
                    if cancelled_run is not None:
                        await cls._finalize_run_files(db, cancelled_run, tolerate_conflict=True)
                        cancelled_run.completed_at = datetime.now(UTC)
                        if user_cancelled:
                            transition_run_status(cancelled_run, "cancelled")
                            # Reopen title generation before another run can claim this session.
                            if run_id in cls._title_sources:
                                await db.execute(
                                    update(ChatSession).where(
                                        ChatSession.id == session_id,
                                        ChatSession.title_generation_status == TitleGenerationStatus.RUNNING.value,
                                    ).values(title_generation_status=TitleGenerationStatus.PENDING.value)
                                )
                            interrupted_message = cls._interrupted_message(cancelled_run, visible_response)
                            db.add(interrupted_message)
                            await db.flush()
                            cancelled_run.result_message_id = interrupted_message.id
                        else:
                            restart_error = describe_error("agent.backendRestarted")
                            transition_run_status(cancelled_run, "failed")
                            cancelled_run.error = restart_error.code
                            error_message = await cls._persist_error_message(
                                db, cancelled_run, restart_error
                            )
                        await cls._persist_run_duration(db, cancelled_run)
                        await db.commit()
                        if error_message is not None:
                            await NotificationService.deliver_message_after_commit(error_message.id)
                        if diagnostics_active:
                            schedule_diagnostic_event(
                                diagnostic_owner,
                                "run.cancelled" if user_cancelled else "run.failed",
                                component="agent",
                                session_id=session_id,
                                run_id=run_id,
                                payload={
                                    "error": None
                                    if user_cancelled
                                    else (
                                        restart_error
                                        or describe_error("agent.backendRestarted")
                                    ).payload()
                                },
                            )
                    if error_message is not None and restart_error is not None:
                        await run_events.publish(
                            run_id,
                            {
                                "type": "message.completed",
                                "message": cls._error_message_event(error_message, restart_error),
                            },
                        )
                    elif interrupted_message is not None:
                        await cls._publish_interruption(cancelled_run, interrupted_message)
                    if user_cancelled:
                        await run_events.publish(
                            run_id,
                            {
                                "type": "run.cancelled",
                                "runId": str(run_id),
                                "agentProfileId": (
                                    str(cancelled_run.agent_profile_id)
                                    if cancelled_run is not None
                                    and cancelled_run.agent_profile_id
                                    else None
                                ),
                                **(
                                    run_timing_payload(cancelled_run)
                                    if cancelled_run is not None
                                    else {}
                                ),
                            },
                        )
                    else:
                        restart_error = restart_error or describe_error(
                            "agent.backendRestarted"
                        )
                        await run_events.publish(
                            run_id,
                            {
                                "type": "run.failed",
                                "runId": str(run_id),
                                "error": restart_error.payload(),
                                "agentProfileId": (
                                    str(cancelled_run.agent_profile_id)
                                    if cancelled_run is not None
                                    and cancelled_run.agent_profile_id
                                    else None
                                ),
                                **(
                                    run_timing_payload(cancelled_run)
                                    if cancelled_run is not None
                                    else {}
                                ),
                            },
                        )
                    raise
                except Exception as exc:
                    if run_completed:
                        logger.exception("Post-run task for agent run %s failed", run_id)
                        return
                    from mato_loop_backend.sessions.service import ACTIVE_RUN_STATUSES

                    logger.exception("Agent run %s failed", run_id)
                    public_error = agent_run_support._public_run_error(exc)
                    interrupted_message = None
                    error_message = None
                    try:
                        await db.rollback()
                        failed_run = await db.get(AgentRun, run_id, with_for_update=True)
                        if failed_run is None or failed_run.status not in ACTIVE_RUN_STATUSES:
                            return
                        await cls._terminalize_incomplete_tool_calls(db, session_id, run_id=run_id)
                        await cls._finalize_run_files(db, failed_run, tolerate_conflict=True)
                        transition_run_status(failed_run, "failed")
                        failed_run.error = public_error.code
                        failed_run.completed_at = datetime.now(UTC)
                        if failed_run.result_message_id is None:
                            if isinstance(exc, ProviderError) and visible_response.content.strip():
                                # Keep the error as the retry target, separate from the visible draft.
                                interrupted_message = cls._interrupted_message(failed_run, visible_response)
                                db.add(interrupted_message)
                            error_message = await cls._persist_error_message(
                                db, failed_run, public_error, before_execution=before_execution,
                            )
                            if visible_response.generation_diagnostics is not None:
                                diagnostics = visible_response.generation_diagnostics
                                runtime_data = diagnostics.get("_matoloop", {})
                                error_message.provider_data = {
                                    **diagnostics,
                                    "_matoloop": agent_run_support._run_metadata(failed_run, **runtime_data),
                                }
                        if before_execution:
                            session = await db.get(ChatSession, session_id)
                            if session is not None and session.title_generation_status == TitleGenerationStatus.RUNNING.value:
                                session.title_generation_status = TitleGenerationStatus.SKIPPED.value
                        await cls._persist_run_duration(db, failed_run)
                        await db.commit()
                    except Exception:
                        logger.exception("Could not persist failure state for agent run %s", run_id)
                        # Do not let a failed cleanup or side effect keep the run active.
                        error_message = None
                        try:
                            await db.rollback()
                            failed_run = await db.get(AgentRun, run_id, with_for_update=True)
                            if failed_run is None or failed_run.status not in ACTIVE_RUN_STATUSES:
                                return
                            transition_run_status(failed_run, "failed")
                            failed_run.error = public_error.code
                            failed_run.completed_at = datetime.now(UTC)
                            await db.commit()
                        except Exception:
                            logger.exception("Could not persist terminal status for agent run %s", run_id)
                            return
                    if diagnostics_active:
                        schedule_diagnostic_event(
                            diagnostic_owner,
                            "run.failed",
                            component="agent",
                            session_id=session_id,
                            run_id=run_id,
                            payload={
                                "error": public_error.payload(),
                                "exceptionClass": type(exc).__name__,
                            },
                        )
                    if error_message is not None:
                        if interrupted_message is not None:
                            await cls._publish_interruption(failed_run, interrupted_message)
                        await run_events.publish(
                            run_id,
                            {
                                "type": "message.completed",
                                "message": cls._error_message_event(error_message, public_error),
                            },
                        )
                    await run_events.publish(
                        run_id,
                        {
                            "type": "run.failed",
                            "runId": str(run_id),
                            "error": public_error.payload(),
                            "agentProfileId": (
                                str(failed_run.agent_profile_id) if failed_run.agent_profile_id else None
                            ),
                            **run_timing_payload(failed_run),
                        },
                    )
                    if error_message is not None:
                        await NotificationService.deliver_message_after_commit(error_message.id)
        finally:
            from mato_loop_backend.agent import session_execution

            session_execution.release(run_id)
            cls._forget_execution(run_id)
            if session_id is not None:
                from mato_loop_backend.sessions.message_queue import schedule_delivery

                schedule_delivery(session_id)

    @classmethod
    def _forget_execution(cls, run_id: UUID) -> None:
        cls._cancellable_runs.discard(run_id)
        cls._session_settings.pop(run_id, None)
        cls._user_cancelled_runs.discard(run_id)
        cls._redirected_runs.discard(run_id)
        cls._interrupted_runs.discard(run_id)
        cls._continuations.pop(run_id, None)
        cls._pending_continuations.discard(run_id)
        cls._voice_continuations.discard(run_id)
        cls._continuation_wakeups.pop(run_id, None)
        cls._instruction_waits.pop(run_id, None)
        cls._provider_active_runs.discard(run_id)
        cls._tool_active_runs.discard(run_id)

    @classmethod
    async def _execute_loop(
        cls,
        db: AsyncSession,
        run: AgentRun,
        visible_response: _VisibleResponse | None = None,
    ) -> None:
        from mato_loop_backend.agent.loop import execute_loop_body

        one_time_secrets: dict[UUID, str] = {}
        try:
            await execute_loop_body(cls, db, run, visible_response, one_time_secrets)
        except BaseException as exc:
            # Failed provider frames can retain raw and encoded image copies in locals.
            pending = [exc]
            seen = set()
            while pending:
                error = pending.pop()
                if id(error) in seen:
                    continue
                seen.add(id(error))
                traceback.clear_frames(error.__traceback__)
                pending.extend(
                    item for item in (error.__cause__, error.__context__) if item is not None
                )
            raise
        finally:
            one_time_secrets.clear()
            from mato_loop_backend.agent import wakeups
            from mato_loop_backend.agent.subagents import cancel_children
            from mato_loop_backend.skill_resources import release_computers

            await wakeups.clear(run.id)
            cleanup = asyncio.gather(cancel_children(cls, run.id), release_computers(run))
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue

    @classmethod
    async def _input_message(cls, db: AsyncSession, run: AgentRun) -> Message | None:
        message = await db.get(Message, run.input_message_id) if run.input_message_id else None
        if isinstance(message, Message):
            return message
        candidates = await cls._records(db, run.session_id, latest_user_only=True)
        return next((item for item in reversed(candidates) if item.role == "user"), None)

    @staticmethod
    async def _records(
        db: AsyncSession, session_id: UUID, *, for_context: bool = False, latest_user_only: bool = False,
        previous: list[Message] | None = None,
    ) -> list[Message]:
        if for_context:
            return await load_records(db, session_id, previous)
        query = select(Message).options(selectinload(Message.attachments)).where(Message.session_id == session_id)
        if latest_user_only:
            query = query.where(Message.role == "user").order_by(Message.created_at.desc(), Message.id.desc()).limit(1)
        else:
            query = query.order_by(Message.created_at, Message.id)
        records = (await db.scalars(query)).all()
        return PairedRecords((item for item in records if item.error_code is None), ToolPairs(records))

    @staticmethod
    async def _terminalize_incomplete_tool_calls(
        db: AsyncSession, session_id: UUID, *, run_id: UUID
    ) -> None:
        records = await PairedRecords.for_runs(db, session_id, {run_id})
        assistant = next((row for row in reversed(records)
                          if row.role == "assistant" and row.tool_calls is not None), None)
        if assistant is None or not assistant.tool_calls:
            return
        results = records.pairs.results.get(assistant.id, {})
        missing = [
            (str(call["id"]), {"toolName": call["name"]} if call.get("name") else {})
            for call in assistant.tool_calls
            if call.get("id") and call["id"] not in results
        ]
        if not missing:
            return
        content = json.dumps(
            error_payload("tool.executionInterrupted"), ensure_ascii=False
        )
        inserted = {
            tool_call_id: Message(
                id=uuid4(),
                session_id=session_id,
                role="tool",
                content=content,
                tool_call_id=tool_call_id,
                trust_level=assistant.trust_level,
                provider_data={"_matoloop": {
                    "runId": str(run_id), "fileOutputsPending": True,
                    "errorCode": "tool.executionInterrupted", **binding,
                }},
            )
            for tool_call_id, binding in missing
        }
        db.add_all(list(inserted.values()))
        await db.flush()

    @classmethod
    def _interrupted_message(cls, run: AgentRun, response: _VisibleResponse) -> Message:
        metadata = agent_run_support._run_metadata(run)
        if run.id in cls._redirected_runs:
            metadata["redirected"] = True
        # A stop before dispatch or between rounds is a host event, not an
        # unconfigured model answer. Keep UI attribution separate from replay.
        if (not response.model_requested and not response.content and not response.reasoning
                and response.reasoning_configuration is None):
            metadata["hostInterruption"] = True
        if response.warnings:
            metadata["warnings"] = list(response.warnings)
        return Message(
            session_id=run.session_id,
            role="assistant",
            content=canonical_assistant_content(response.content),
            model_name=run.model_name,
            generation_status="interrupted",
            attachments=[],
            trust_level=run.trust_level or "public",
            public_reasoning={**response.reasoning, "status": "interrupted"} if response.reasoning else None,
            provider_data=response.partial_provider_data(metadata),
            created_at=datetime.now(UTC),
        )

    @staticmethod
    async def _publish_interruption(run: AgentRun, message: Message) -> None:
        from mato_loop_backend.sessions.serialization import message_payload

        payload = message_payload(message, attribution=(run.id, run.agent_profile_id))
        payload["activeDurationMs"] = run.active_duration_ms
        await run_events.publish(run.id, {"type": "message.interrupted", "message": payload})

    @staticmethod
    async def _persist_error_message(
        db: AsyncSession,
        run: AgentRun,
        error: ErrorDescriptor,
        *,
        before_execution: bool = False,
    ) -> Message:
        metadata = {"beforeExecution": True} if before_execution else {}
        existing = await db.scalar(
            select(Message).where(Message.error_run_id == run.id).limit(1)
        )
        if existing is not None:
            provider_data = dict(existing.provider_data or {})
            runtime_data = provider_data.get("_matoloop")
            existing.provider_data = {
                **provider_data,
                "_matoloop": agent_run_support._run_metadata(
                    run,
                    **{**(runtime_data if isinstance(runtime_data, dict) else {}), **metadata},
                ),
            }
            run.result_message_id = existing.id
            await db.flush()
            return existing
        message = Message(
            session_id=run.session_id,
            role="assistant",
            content="",
            model_name=run.model_name,
            trust_level=run.trust_level or TrustLevel.PUBLIC.value,
            error_code=error.code,
            error_params=error.params,
            error_run_id=run.id,
            provider_data={"_matoloop": agent_run_support._run_metadata(run, **metadata)},
            created_at=datetime.now(UTC),
        )
        db.add(message)
        await db.flush()
        run.result_message_id = message.id
        await NotificationService.create_for_message(db, message)
        return message

    @classmethod
    async def _start_git_tracking(cls, db: AsyncSession, run: AgentRun, request: PermissionRequest | None) -> None:
        # Delegation can write on behalf of the parent without a parent file permission.
        if run.parent_run_id or hasattr(run, "_git_start"):
            return
        if request is not None:
            uncertain_shell = request.capability == "shell.read" and not (request.approval_details or {}).get("shellAnalysisComplete")
            if not uncertain_shell and request.capability not in {
                "filesystem.write", "filesystem.delete", "shell.write", "shell.delete",
            }:
                return
        # Cache failed attempts too. This attribute is transient, not part of the persisted run.
        run._git_start = await cls._git_overview(db, run)

    @staticmethod
    async def _git_overview(db: AsyncSession, run: AgentRun) -> tuple[UUID, str, GitReviewResponse] | None:
        from mato_loop_backend.sessions.service import execution_filesystem_policy

        agent_id, path = run.execution_agent_id, run.current_directory_snapshot
        if not agent_id or not path or "git.review.head" not in (run.execution_operations or ()):
            return None
        session = await db.get(ChatSession, run.session_id)
        agent = await db.get(ExecutionAgent, agent_id, populate_existing=True)
        if (not session or session.session_type == "ephemeral" or not agent or agent.revoked_at is not None
                or agent.user_id != session.user_id or agent.revision != run.execution_agent_revision
                or execution_filesystem_policy(agent, path) == "deny" or not await group_allows_computer(db, agent)):
            return None
        client = ExecutionClient(agent_id, frozenset(run.execution_operations),
                                 expected_generation=execution_agent_connections.generation(agent_id))
        try:
            state = await client.request("git.review.head", {"path": path}, GitReviewResponse, timeout=5)
        except ExecutionClientError:
            return None
        if not state.repository or state.truncated or not within(path, state.repository):
            return None
        return agent_id, path, state

    @staticmethod
    async def _persist_run_duration(db: AsyncSession, run: AgentRun) -> None:
        if run.result_message_id is None:
            return
        message = await db.get(Message, run.result_message_id)
        if not isinstance(message, Message):
            return
        provider_data = dict(message.provider_data or {})
        runtime_data = provider_data.get("_matoloop")
        runtime_data = dict(runtime_data) if isinstance(runtime_data, dict) else {}
        git_start = getattr(run, "_git_start", None)
        if git_start and git_start[:2] == (run.execution_agent_id, run.current_directory_snapshot):
            end = await AgentRuntime._git_overview(db, run)
            if end:
                changes = git_start[2].changes_to(end[2])
                if changes is not None:
                    runtime_data["gitChanges"] = {"executionAgentId": str(end[0]), **changes}
        performance = runtime_data.get("performance")
        performance = dict(performance) if isinstance(performance, dict) else {}
        performance["activeDurationMs"] = max(0, run.active_duration_ms or 0)
        message.provider_data = {
            **provider_data,
            "_matoloop": {**runtime_data, "performance": performance},
        }

    @staticmethod
    def _error_message_event(message: Message, error: ErrorDescriptor) -> dict[str, Any]:
        return {
            "id": str(message.id),
            "role": "assistant",
            "kind": "runtime_error",
            "state": "error",
            "origin": "host",
            "content": error.message,
            "createdAt": message.created_at.isoformat(),
            "modelName": message.model_name,
            "generationStatus": message.generation_status or "completed",
            "toolCalls": None,
            "reasoning": None,
            "error": error.payload(),
            "runId": str(message.error_run_id) if message.error_run_id else None,
            "agentProfileId": (
                (message.provider_data or {}).get("_matoloop", {}).get("agentProfileId")
            ),
        }

    @classmethod
    async def _finalize_run_files(
        cls, db: AsyncSession, run: AgentRun, *, tolerate_conflict: bool = False
    ) -> bool:
        session = await db.get(ChatSession, run.session_id)
        if session is None:
            return True
        if session.session_type == "ephemeral":
            return True
        if not tolerate_conflict:
            limits = await SettingsStore.load(db, InstanceLimits)
            await AttachmentService(settings=limits).finalize_run(db, session, run.id)
            return True
        try:
            async with db.begin_nested():
                limits = await SettingsStore.load(db, InstanceLimits)
                await AttachmentService(settings=limits).finalize_run(db, session, run.id)
        except (AttachmentError, RootFileError, SessionStorageError, OSError):
            logger.exception(
                "Run %s file finalization failed; attachment publication remains pending", run.id
            )
            return False
        return True

    @classmethod
    async def recover(cls, db: AsyncSession) -> int:
        runs = list(
            (
                await db.scalars(
                    select(AgentRun)
                    .where(
                        AgentRun.status.in_(
                            ["queued", "running", "waiting_approval", "waiting_input"]
                        )
                    )
                    .with_for_update()
                )
            ).all()
        )
        error = describe_error("agent.backendRestarted")
        finalized = set()
        for run in runs:
            if await cls._finalize_run_files(db, run, tolerate_conflict=True):
                finalized.add(run.id)
            duration_complete = run.status != "running"
            if run.parent_run_id is not None:
                run.active_started_at = None
                transition_run_status(run, "failed")
                run.error = error.code
                run.internal_result = json.dumps({"error": error.payload()}, ensure_ascii=False)
                run.completed_at = datetime.now(UTC)
                continue
            await cls._terminalize_incomplete_tool_calls(db, run.session_id, run_id=run.id)
            run.active_started_at = None
            transition_run_status(run, "failed")
            run.error = error.code
            run.completed_at = datetime.now(UTC)
            await cls._persist_error_message(db, run, error)
            if duration_complete:
                await cls._persist_run_duration(db, run)
        sessions = (await db.scalars(select(ChatSession))).all()
        for session in sessions:
            files = RootFileService(session.id, project_id=session.project_id)
            try:
                pending_ids = set(await asyncio.to_thread(files.pending_run_ids))
            except SessionStorageError as exc:
                if exc.code != "sessionStorage.sessionNotFound":
                    logger.warning(
                        "Cannot discover pending run files for session %s (%s)", session.id, exc.code
                    )
                pending_ids = set()
            pending_messages = (
                await db.scalars(
                    select(Message).where(
                        Message.session_id == session.id,
                        Message.provider_data["_matoloop"]["fileOutputsPending"].astext == "true",
                    )
                )
            ).all()
            for message in pending_messages:
                state = (message.provider_data or {}).get("_matoloop", {})
                if state.get("pendingAttachments") or state.get("fileActions"):
                    pending_ids.add(UUID(state["runId"]))
            for run_id in pending_ids:
                if run_id in finalized:
                    continue
                run = await db.get(AgentRun, run_id)
                if run is not None and run.session_id == session.id:
                    await cls._finalize_run_files(db, run, tolerate_conflict=True)
        await db.flush()
        return len(runs)

    _summarize = staticmethod(summarize)

    @staticmethod
    async def _generate_title(
        run_id: UUID,
        session_id: UUID,
        input_message_id: UUID,
        expected_title: str,
        *,
        after: asyncio.Task[None] | None = None,
    ) -> None:
        from mato_loop_backend.agent.titles import generate_title

        return await generate_title(run_id, session_id, input_message_id, expected_title, after=after)

    @staticmethod
    async def _fail_title_generation(db: AsyncSession, session_id: UUID) -> None:
        try:
            await db.rollback()
            await db.execute(
                update(ChatSession)
                .where(
                    ChatSession.id == session_id,
                    ChatSession.title_generation_status
                    == TitleGenerationStatus.RUNNING.value,
                )
                .values(title_generation_status=TitleGenerationStatus.FAILED.value)
            )
            await db.commit()
        except Exception:
            logger.warning(
                "Title status for session %s could not be saved",
                session_id,
                exc_info=True,
            )

    @staticmethod
    def _within_authorization_ceiling(
        ceiling: dict[str, Any] | None, call: ToolCall, request: PermissionRequest,
    ) -> bool:
        if ceiling is not None and (call.name in DELEGATION_TOOLS or call.name not in ceiling["toolNames"]):
            return False
        while ceiling is not None:
            defaults = (
                ceiling["integrationDefaults"].get(str(request.policy_integration_id), {})
                if request.policy_integration_id is not None else ceiling["actionDefaults"]
            )
            if request.capability not in defaults:
                return False
            ceiling = ceiling.get("offeredCeiling")
        return True

    @staticmethod
    async def _load_authorization_inputs(
        db: AsyncSession,
        run: AgentRun,
        chat_session: ChatSession,
        *, call: ToolCall | None = None, request: PermissionRequest | None = None,
    ) -> _AuthorizationInputs | None:
        if await is_session_deleted(db, chat_session):
            raise AgentRunError("session.inTrash")
        await ensure_run_access(db, chat_session, run.automation_origin)
        apply_run_session_settings(chat_session, run)
        origin = await permission_origin(db, chat_session)
        ceiling = await delegation_snapshot(db, run, chat_session)
        if call is not None and request is not None and not AgentRuntime._within_authorization_ceiling(ceiling, call, request):
            return None
        agent_profile_id = run.agent_profile_id or chat_session.agent_profile_id
        trust = TrustLevel(run.trust_level or TrustLevel.PUBLIC.value)
        integration_settings = await load_effective_integrations(
            db, chat_session.user_id
        )
        try:
            tool_settings, _profile = await load_agent_profile_tools(
                db,
                chat_session.user_id,
                agent_profile_id,
                trust,
                integrations=integration_settings,
            )
        except AgentProfileUnavailable:
            return None
        if ceiling is not None and _profile is not None and not _profile.enabled:
            return None
        integration_settings = filter_agent_profile_integrations(
            integration_settings, _profile, allowed_ids=integration_ceiling_ids(ceiling)
        )
        session_write_paths = getattr(_profile, "session_write_paths", None)
        ceiling_paths = session_write_paths_ceiling(ceiling)
        if ceiling_paths is not None:
            session_write_paths = (
                ceiling_paths
                if session_write_paths is None
                else sorted(set(session_write_paths) & set(ceiling_paths))
            )
        return _AuthorizationInputs(
            origin.id, ceiling, agent_profile_id, tool_settings, _profile,
            integration_settings, session_write_paths,
        )

    @classmethod
    async def _repository_instruction_authorizer(
        cls, db: AsyncSession, run: AgentRun, chat_session: ChatSession, call: ToolCall,
        root_files: RootFileService,
    ) -> Callable[[PermissionRequest], Awaitable[PermissionDecision]]:
        """Return a check-only authorizer for one discovery, never for a later effect check."""
        inputs = await cls._load_authorization_inputs(db, run, chat_session)
        agent = (await db.get(ExecutionAgent, run.execution_agent_id, populate_existing=True)
                 if inputs is not None and run.execution_agent_id is not None else None)

        async def authorize(request: PermissionRequest) -> PermissionDecision:
            if inputs is None or not inputs.profile.repository_instructions_enabled:
                return PermissionDecision.DENY
            return await cls._authorize(
                db, run, chat_session, call, request, root_files=root_files,
                check_only=True, authorization_inputs=inputs,
                checked_execution_agent=agent if isinstance(agent, ExecutionAgent) else None,
            )

        return authorize

    @classmethod
    async def _authorize(
        cls,
        db: AsyncSession,
        run: AgentRun,
        chat_session: ChatSession,
        call: ToolCall,
        request: PermissionRequest,
        root_files: RootFileService,
        approval_resolution: dict[str, str] | None = None,
        *,
        check_only: bool = False,
        authorization_inputs: _AuthorizationInputs | None = None,
        checked_execution_agent: ExecutionAgent | None = None,
        bound_integration_id: str | None = None,
    ) -> PermissionDecision:
        if approval_resolution is not None:
            # One tool call may require several independent permission checks.
            approval_resolution.pop("denial_reason", None)
        options = noninteractive_policy(run)
        restricted = options is not None
        if restricted:
            if (
                run.session_id != chat_session.id
                or run.parent_run_id is not None
                or chat_session.parent_session_id is not None
                or not options.allows_call(call)
                or request.capability != options.allowed_actions.get(call.name)
                or request.resource_type != "integration_operation"
                or request.policy_integration_id is None
                or str(request.policy_integration_id) != bound_integration_id
            ):
                return PermissionDecision.DENY
            await cls._ensure_user_active(db, chat_session.user_id)
        inputs = authorization_inputs if check_only and not restricted else None
        if inputs is None:
            inputs = await cls._load_authorization_inputs(db, run, chat_session, call=call, request=request)
        if inputs is None or not _tool_available(call.name, inputs.tools):
            return PermissionDecision.DENY
        ceiling = inputs.ceiling
        if not cls._within_authorization_ceiling(ceiling, call, request):
            return PermissionDecision.DENY
        origin_id = inputs.origin_id
        permission_namespace = {"permission_session_id": origin_id} if origin_id != chat_session.id else {}
        agent_profile_id = inputs.profile_id
        tool_settings, _profile = inputs.tools, inputs.profile
        integration_settings = inputs.integrations
        session_write_paths = inputs.session_write_paths
        policy = agent_run_support._tool_policy(tool_settings, integration_settings, request)
        if (
            call.name == "customize_matoloop"
            and (_profile.base_profile_id or _profile.id) == PLAN_PROFILE_ID
            and request.capability == "settings.personal.update"
            and policy == ToolExecutionPolicy.AUTO
        ):
            policy = ToolExecutionPolicy.ASK
        external_working_directory_policy = agent_run_support._external_working_directory_policy(tool_settings)
        sensitive_request = replace(
            request, capability="sensitive_data.access", resource_type="sensitive_data",
            policy_integration_id=None, policy_resource_key=None,
        )
        sensitive_data_policy = agent_run_support._tool_policy(tool_settings, integration_settings, sensitive_request)
        if ceiling is not None:
            ceiling_policy = agent_run_support._tool_policy(
                ceiling_settings(ceiling, TrustLevel(run.trust_level)), integration_settings, request,
                snapshot=ceiling,
            )
            policies = (ToolExecutionPolicy.AUTO, ToolExecutionPolicy.ASK, ToolExecutionPolicy.DISABLED)
            policy = max((policy, ceiling_policy), key=policies.index)
            external_working_directory_policy = max(
                (
                    external_working_directory_policy,
                    agent_run_support._external_working_directory_policy(
                        ceiling_settings(ceiling, TrustLevel(run.trust_level)), snapshot=ceiling,
                    ),
                ),
                key=policies.index,
            )
            sensitive_data_policy = max((
                sensitive_data_policy,
                agent_run_support._tool_policy(
                    ceiling_settings(ceiling, TrustLevel(run.trust_level)), integration_settings,
                    sensitive_request, snapshot=ceiling,
                ),
            ), key=policies.index)
        if restricted and (
            policy != ToolExecutionPolicy.AUTO
            or request.sensitive_access and sensitive_data_policy != ToolExecutionPolicy.AUTO
        ):
            return PermissionDecision.DENY
        if request.sensitive_access and sensitive_data_policy == ToolExecutionPolicy.ASK:
            request = replace(request, available_decisions=("allow_once", "deny"))
        input_files = ceiling.get("delegatedInputFiles") if ceiling is not None else None
        delegated_file_read = bool(
            input_files and input_files["runId"] == str(run.id)
            and call.name == "read" and request.action_kind == "read"
            and request.capability == "filesystem.read" and request.resource_type == "execution_directory"
            and run.execution_agent_id is not None and not request.sensitive_access
            and all(input_files[key] == value for key, value in input_file_binding(run, chat_session).items())
            and any(request.resource_scope == execution_directory_scope(run.execution_agent_id, path)
                    for path in input_files["paths"])
        )
        decision = await PermissionPolicy.evaluate(
            db,
            chat_session,
            request,
            root_files,
            policy,
            external_working_directory_policy=external_working_directory_policy,
            sensitive_data_policy=sensitive_data_policy,
            agent_profile_id=agent_profile_id,
            trust_level=TrustLevel(run.trust_level or TrustLevel.PUBLIC.value),
            session_write_paths=session_write_paths,
            temporary_files_enabled=tool_settings._temporary_files_enabled and temporary_files_ceiling(ceiling),
            delegated_file_read=delegated_file_read,
            approval_resolution=approval_resolution,
            **({"checked_execution_agent": checked_execution_agent} if check_only and checked_execution_agent is not None else {}),
            run_id=run.id,
            **permission_namespace,
        )
        if restricted:
            return PermissionDecision.ALLOW if decision == PermissionDecision.ALLOW else PermissionDecision.DENY
        if (
            decision == PermissionDecision.ASK and request.action_kind == "browser_action"
            and not check_only
        ):
            from mato_loop_backend.integrations.browser.adapter import capture_browser_approval

            request = await capture_browser_approval(
                request, call, chat_session, run, approval_resolution,
                before_snapshot=db.commit,
            )
        action_grant = dict(
            session_id=origin_id, run_id=run.id, capability=request.capability,
            resource_type="run_action",
            resource_scope=agent_run_support._run_action_scope(request, call),
            agent_profile_id=agent_profile_id,
            trust_level=run.trust_level or TrustLevel.PUBLIC.value,
        )
        action_approved = decision == PermissionDecision.ASK and isinstance(
            await db.scalar(select(PermissionGrant.id).filter_by(**action_grant)), UUID
        )
        # A single-call resolution lives only in this tool invocation. Check
        # its scope after policy evaluation, never instead of policy evaluation.
        single_call_key = f"single_call:{run.id}:{call.id}:{agent_profile_id}:{run.trust_level}:{action_grant['resource_scope']}"
        if decision == PermissionDecision.ASK and approval_resolution and approval_resolution.get(single_call_key) == "allow_once":
            action_approved = True
        browser_approval_key = None
        if approval_resolution is not None and (
            request.resource_type == "execution_administrator"
            or request.action_kind.startswith("browser_") and (check_only or decision == PermissionDecision.ASK)
        ):
            browser_approval_key = ("administrator_approved:" if request.resource_type == "execution_administrator" else "browser_approved:") + json.dumps([
                str(run.id), call.id, call.name, str(chat_session.id), str(chat_session.user_id),
                str(origin_id), str(agent_profile_id), run.trust_level or TrustLevel.PUBLIC.value,
                request.capability, request.resource_type, request.resource_scope,
                request.use_integration_policy, str(request.policy_integration_id),
                request.policy_resource_key, request.sensitive_access,
            ])
        if action_approved:
            decision = PermissionDecision.ALLOW
            if browser_approval_key is not None:
                approval_resolution[browser_approval_key] = "allow_once"
        edited_approval = (
            approval_resolution.get("argument_edit_approved")
            if approval_resolution is not None
            else None
        )
        try:
            edited_approval = json.loads(edited_approval) if edited_approval else None
        except (TypeError, ValueError):
            edited_approval = None
        if (
            not check_only
            and isinstance(edited_approval, dict)
            and edited_approval.get("arguments") == call.arguments
            and edited_approval.get("permission")
            == agent_run_support._argument_edit_permission_binding(request)
        ):
            approval_resolution.pop("argument_edit_approved", None)
            if decision == PermissionDecision.DENY:
                return PermissionDecision.DENY
            approval_resolution[single_call_key] = "allow_once"
            if browser_approval_key is not None:
                approval_resolution[browser_approval_key] = "allow_once"
            return PermissionDecision.ALLOW
        if (
            decision == PermissionDecision.ASK
            and (check_only or request.resource_type == "execution_administrator")
            and browser_approval_key is not None
            and approval_resolution.get(browser_approval_key) in {"allow_once", "allow_session"}
        ):
            return PermissionDecision.ALLOW
        if check_only:
            return decision
        from mato_loop_backend.agent.session_execution import has_other_runs

        if (decision in {PermissionDecision.ALLOW, PermissionDecision.ASK}
                and chat_session.parent_session_id is None and has_other_runs(run.id, chat_session.id)):
            from mato_loop_backend.agent.interaction_context import existing_action
            from mato_loop_backend.permissions.requests import prepare_file_grants

            request = await prepare_file_grants(request, root_files)
            if await existing_action(db, chat_session, run, call, request) is not None:
                # Only the original waiter may continue this exact bound action.
                raise ToolCallSuperseded
        if decision != PermissionDecision.ASK:
            draft_file = (request.approval_details or {}).get("draftFile")
            if delegated_file_read and decision == PermissionDecision.ALLOW and approval_resolution is not None:
                approval_resolution["delegated_input_file"] = request.resource_scope
            if (
                decision == PermissionDecision.ALLOW
                and approval_resolution is not None
                and isinstance(draft_file, dict)
                and isinstance(draft_file.get("initialRevision"), str)
            ):
                approval_resolution["expected_revision"] = draft_file["initialRevision"]
            return decision
        from mato_loop_backend.permissions.requests import prepare_file_grants

        request = await prepare_file_grants(request, root_files)
        definition = (
            tool_registry._combined_definitions(effective_execution_integration_settings(
                integration_settings, run.execution_agent_id,
                agent_run_support._effective_execution_operations(run),
            ))[0].get(call.name)
            or tool_registry._operation_definitions.get(call.name)
        )
        resolution = await cls._request_approval(
            db,
            run,
            chat_session,
            call,
            request,
            definition=definition,
            argument_edit=agent_run_support._argument_edit_payload(
                definition, {**call.arguments, **(request.approval_edit_defaults or {})},
            ),
        )
        if await is_session_deleted(db, chat_session):
            raise AgentRunError("session.inTrash")
        await db.refresh(chat_session)
        await ensure_run_access(db, chat_session, run.automation_origin)
        if isinstance(resolution, ApprovalResolution) and resolution.argument_edits:
            edits = {
                (name,): value for name, value in (request.approval_edit_defaults or {}).items()
            }
            edits.update(resolution.argument_edits)
            raise ToolArgumentsEdited(
                tuple(edits.items()),
                agent_run_support._argument_edit_permission_binding(request),
            )
        approval_decision = (
            resolution.decision if isinstance(resolution, ApprovalResolution) else resolution
        )
        if approval_decision == "deny":
            return PermissionDecision.USER_DENIED
        if approval_decision not in {"allow_once", "allow_session"}:
            return PermissionDecision.DENY
        if (
            isinstance(resolution, ApprovalResolution)
            and resolution.expected_revision is not None
            and approval_resolution is not None
        ):
            approval_resolution["expected_revision"] = resolution.expected_revision
        apply_run_session_settings(chat_session, run)
        integration_settings = await load_effective_integrations(
            db, chat_session.user_id
        )
        try:
            tool_settings, _profile = await load_agent_profile_tools(
                db,
                chat_session.user_id,
                agent_profile_id,
                TrustLevel(run.trust_level or TrustLevel.PUBLIC.value),
                integrations=integration_settings,
            )
        except AgentProfileUnavailable:
            return PermissionDecision.DENY
        if ceiling is not None and _profile is not None and not _profile.enabled:
            return PermissionDecision.DENY
        if not _tool_available(call.name, tool_settings):
            return PermissionDecision.DENY
        integration_settings = filter_agent_profile_integrations(
            integration_settings, _profile, allowed_ids=integration_ceiling_ids(ceiling)
        )
        session_write_paths = getattr(_profile, "session_write_paths", None)
        ceiling_paths = session_write_paths_ceiling(ceiling)
        if ceiling_paths is not None:
            session_write_paths = (
                ceiling_paths
                if session_write_paths is None
                else sorted(set(session_write_paths) & set(ceiling_paths))
            )
        current_policy = agent_run_support._tool_policy(tool_settings, integration_settings, request)
        current_external_working_directory_policy = agent_run_support._external_working_directory_policy(tool_settings)
        current_sensitive_data_policy = agent_run_support._tool_policy(tool_settings, integration_settings, sensitive_request)
        if ceiling is not None:
            ceiling_policy = agent_run_support._tool_policy(
                ceiling_settings(ceiling, TrustLevel(run.trust_level)), integration_settings, request,
                snapshot=ceiling,
            )
            current_policy = max((current_policy, ceiling_policy), key=policies.index)
            current_external_working_directory_policy = max(
                (
                    current_external_working_directory_policy,
                    agent_run_support._external_working_directory_policy(
                        ceiling_settings(ceiling, TrustLevel(run.trust_level)), snapshot=ceiling,
                    ),
                ),
                key=policies.index,
            )
            current_sensitive_data_policy = max((
                current_sensitive_data_policy,
                agent_run_support._tool_policy(
                    ceiling_settings(ceiling, TrustLevel(run.trust_level)), integration_settings,
                    sensitive_request, snapshot=ceiling,
                ),
            ), key=policies.index)
        current_decision = await PermissionPolicy.evaluate(
            db,
            chat_session,
            request,
            root_files,
            current_policy,
            external_working_directory_policy=current_external_working_directory_policy,
            sensitive_data_policy=current_sensitive_data_policy,
            approval_resolution=approval_resolution,
            agent_profile_id=agent_profile_id,
            trust_level=TrustLevel(run.trust_level or TrustLevel.PUBLIC.value),
            session_write_paths=session_write_paths,
            temporary_files_enabled=tool_settings._temporary_files_enabled and temporary_files_ceiling(ceiling),
            run_id=run.id,
            **permission_namespace,
        )
        if isinstance(resolution, ApprovalResolution) and resolution.single_call_scope is not None:
            if (current_decision == PermissionDecision.DENY or approval_decision != "allow_once"
                    or resolution.single_call_scope != action_grant["resource_scope"]):
                return PermissionDecision.DENY
            if approval_resolution is not None:
                approval_resolution[single_call_key] = "allow_once"
        elif current_decision == PermissionDecision.ASK and "allow_session" in request.available_decisions and any(
            grant.resource_type in {"execution_path", "session_path", "personal_secret", "personal_variable"}
            for grant in request.effective_session_grants
        ):
            return PermissionDecision.DENY
        if current_decision != PermissionDecision.DENY and browser_approval_key is not None:
            approval_resolution[browser_approval_key] = approval_decision
        return (
            PermissionDecision.DENY
            if current_decision == PermissionDecision.DENY
            else PermissionDecision.ALLOW
        )

    @classmethod
    async def _request_approval(
        cls,
        db: AsyncSession,
        run: AgentRun,
        chat_session: ChatSession,
        call: ToolCall,
        permission: PermissionRequest,
        *,
        definition: ToolDefinition | None = None,
        argument_edit: dict[str, Any] | None = None,
    ) -> str | ApprovalResolution:
        from mato_loop_backend.permissions.requests import request_approval

        return await request_approval(cls, db, run, chat_session, call, permission, definition=definition, argument_edit=argument_edit)

    @staticmethod
    def claim_approval_resolution(approval_id: UUID) -> bool:
        return approval_coordinator.claim_resolution(approval_id)

    @staticmethod
    def release_approval_resolution(approval_id: UUID) -> None:
        approval_coordinator.release_resolution(approval_id)

    @staticmethod
    def resolve_approval(
        approval_id: UUID, decision: str | ApprovalResolution
    ) -> bool:
        return approval_coordinator.complete_resolution(approval_id, decision)

    @classmethod
    async def _request_question(
        cls,
        db: AsyncSession,
        run: AgentRun,
        chat_session: ChatSession,
        call: ToolCall,
        questions: QuestionRequestArguments,
    ) -> (
        dict[str, list[str]]
        | ProtectedQuestionResolution
        | Literal["rejected"]
        | None
    ):
        from mato_loop_backend.agent.questions import request_question

        return await request_question(cls, db, run, chat_session, call, questions)

    @staticmethod
    def claim_question_resolution(question_id: UUID) -> bool:
        return question_coordinator.claim_resolution(question_id)

    @staticmethod
    def release_question_resolution(question_id: UUID) -> None:
        question_coordinator.release_resolution(question_id)

    @staticmethod
    def resolve_question(
        question_id: UUID, answers: dict[str, list[str]] | Literal["rejected"]
    ) -> bool:
        return question_coordinator.complete_resolution(question_id, answers)

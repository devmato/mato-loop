from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.files.storage import SessionStorageError
from mato_loop_backend.group_access import require_group_permission
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    Message,
    TitleGenerationStatus,
    UserAccount,
)
from mato_loop_backend.sessions.cleanup import deleting_child_sessions

_ACTIVE_RUN_STATUSES = ("queued", "running", "waiting_approval", "waiting_input")


class ChatHistoryError(RuntimeError):
    def __init__(self, code: str, status_code: int) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class UndoUserMessageResult:
    content: str


@dataclass(frozen=True, slots=True)
class RetryFailedMessageResult:
    run: AgentRun


class ChatHistoryService:
    @staticmethod
    async def _owned_session(
        db: AsyncSession,
        session_id: UUID,
        user_id: UUID,
        *,
        for_update: bool = True,
    ) -> ChatSession:
        statement = select(ChatSession).where(
            ChatSession.id == session_id, ChatSession.user_id == user_id
        )
        if for_update:
            statement = statement.with_for_update()
        session = await db.scalar(statement)
        if session is None:
            raise ChatHistoryError("session.notFound", 404)
        if session.project_id is not None:
            await require_group_permission(db, user_id, "projects")
        if session.parent_session_id is not None:
            raise ChatHistoryError("session.readOnly", 403)
        from mato_loop_backend.voice.admission import active_connection

        if await active_connection(db, session_id):
            raise ChatHistoryError("voice.busy", 409)
        return session

    @staticmethod
    async def _messages(db: AsyncSession, session_id: UUID) -> list[Message]:
        return list(
            (
                await db.scalars(
                    select(Message)
                    .where(Message.session_id == session_id)
                    .options(selectinload(Message.attachments))
                    .order_by(Message.created_at, Message.id)
                )
            ).all()
        )

    @staticmethod
    async def _active_run(db: AsyncSession, session_id: UUID) -> AgentRun | None:
        return await db.scalar(
            select(AgentRun)
            .where(
                AgentRun.session_id == session_id,
                AgentRun.parent_run_id.is_(None),
                AgentRun.status.in_(_ACTIVE_RUN_STATUSES),
            )
            .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
            .execution_options(populate_existing=True)
        )

    @staticmethod
    async def retry_source(
        db: AsyncSession,
        *,
        session_id: UUID,
        messages: list[Message],
        message_id: UUID,
        paged: bool = False,
    ) -> AgentRun | None:
        if not messages or messages[-1].id != message_id:
            return None
        target = messages[-1]
        if target.role != "assistant":
            return None
        host = (target.provider_data or {}).get("_matoloop", {})
        if target.error_code and target.error_run_id:
            run = await db.get(AgentRun, target.error_run_id)
            if not run or run.status != "failed":
                return None
        elif target.generation_status == "interrupted" and not host.get("redirected") and not host.get("voice"):
            run = await db.scalar(select(AgentRun).where(
                AgentRun.session_id == session_id, AgentRun.result_message_id == target.id,
                AgentRun.status == "cancelled",
            ))
        else:
            return None
        if not run or run.session_id != session_id or not run.input_message_id:
            return None
        user_index = next(
            (index for index, message in enumerate(messages)
             if message.id == run.input_message_id and message.role == "user"),
            None,
        )
        # All attempts share the original input and its per-run snapshots. A
        # different request (including an interleaved review) still blocks retry.
        if user_index is None:
            if not paged:
                return None
            meta = Message.provider_data["_matoloop"]
            anchor = (await db.execute(select(
                Message.created_at, Message.id, meta["maxToolCallsByRun"].label("attempts"),
            ).where(
                Message.id == run.input_message_id, Message.session_id == session_id, Message.role == "user",
            ))).one_or_none()
            if anchor is None:
                return None
            attempts = {str(run.id), *(anchor.attempts or {})}
            owner = meta["runId"].as_string()
            continuation = meta["continuationRunId"].as_string()
            conflict = await db.scalar(select(select(Message.id).where(
                Message.session_id == session_id,
                tuple_(Message.created_at, Message.id) > (anchor.created_at, anchor.id),
                or_(
                    owner.not_in(attempts),
                    Message.error_run_id != run.id,
                    and_(Message.role == "user", or_(continuation.is_(None), continuation.not_in(attempts))),
                ),
            ).exists()))
            return None if conflict else run
        anchor_meta = (messages[user_index].provider_data or {}).get("_matoloop", {})
        attempts = {str(run.id), *anchor_meta.get("maxToolCallsByRun", {})}
        for message in messages[user_index + 1:]:
            metadata = (message.provider_data or {}).get("_matoloop", {})
            if (
                (metadata.get("runId") is not None and metadata["runId"] not in attempts)
                or message.error_run_id not in (None, run.id)
                or (message.role == "user" and metadata.get("continuationRunId") not in attempts)
            ):
                return None
        return run

    @classmethod
    async def _lock_after_cancelling_active_run(
        cls, db: AsyncSession, session_id: UUID, user_id: UUID
    ) -> ChatSession:
        for _attempt in range(3):
            await cls._owned_session(db, session_id, user_id, for_update=False)
            run_ids = list((await db.scalars(select(AgentRun.id).where(
                AgentRun.session_id == session_id,
                AgentRun.parent_run_id.is_(None),
                AgentRun.status.in_(_ACTIVE_RUN_STATUSES),
            ))).all())
            await db.rollback()
            await asyncio.gather(*(AgentRuntime.cancel_and_wait(run_id) for run_id in run_ids))
            await AgentRuntime.cancel_descendants(session_id)
            session = await cls._owned_session(db, session_id, user_id)
            if await cls._active_run(db, session_id) is None:
                return session
            await db.rollback()
        raise ChatHistoryError("session.runInactive", 409)

    @classmethod
    async def _delete_message_suffix(
        cls,
        db: AsyncSession,
        messages: list[Message],
        start: int,
    ) -> None:
        removed = messages[start:]
        if not removed:
            return
        from mato_loop_backend.agent.background_compaction import background_compactions
        from mato_loop_backend.memory.session_summaries import invalidate_summaries

        session_id = removed[0].session_id
        removed_ids = {message.id for message in removed}
        await invalidate_summaries(db, session_id)
        # A suffix deletion cannot affect a completed prefix if both anchors survive.
        await background_compactions.clear(db, ChatSession.id == session_id,
                                           ChatSession.compaction_draft["keep_id"].as_string().in_(list(map(str, removed_ids))))
        background_compactions.discard_sessions({session_id}, removed_ids)
        await db.execute(
            delete(Message)
            .where(Message.id.in_(removed_ids))
            .execution_options(synchronize_session=False)
        )

    @classmethod
    async def _commit(cls, db: AsyncSession) -> None:
        async def commit() -> None:
            await db.commit()

        task = asyncio.create_task(commit())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        except BaseException:
            await db.rollback()
            raise

    @classmethod
    async def undo_user_message(
        cls,
        db: AsyncSession,
        *,
        session_id: UUID,
        user_id: UUID,
        message_id: UUID,
    ) -> UndoUserMessageResult:
        session = await cls._lock_after_cancelling_active_run(db, session_id, user_id)
        messages = await cls._messages(db, session_id)
        target = next((message for message in messages if message.id == message_id), None)
        if target is None or target.role != "user":
            raise ChatHistoryError("session.messageNotFound", 404)

        target_index = messages.index(target)
        content = target.content
        run_ids = None if target_index == 0 else list(
            (await db.scalars(
                select(AgentRun.id).where(
                    AgentRun.session_id == session_id,
                    AgentRun.input_message_id.in_([message.id for message in messages[target_index:]]),
                )
            )).all()
        )
        try:
            async with deleting_child_sessions(db, session_id, spawned_by_run_ids=run_ids):
                await cls._delete_message_suffix(db, messages, target_index)
                if target_index == 0 and session.title_generation_status != TitleGenerationStatus.SKIPPED.value:
                    session.title = "Neue Session"
                    session.title_generation_status = TitleGenerationStatus.PENDING.value
                await cls._commit(db)
        except (OSError, SessionStorageError) as exc:
            raise ChatHistoryError("session.storageUnavailable", 500) from exc
        return UndoUserMessageResult(content)

    @classmethod
    async def retry_failed_message(
        cls,
        db: AsyncSession,
        *,
        session_id: UUID,
        user_id: UUID,
        message_id: UUID,
    ) -> RetryFailedMessageResult:
        await db.execute(select(UserAccount.id).where(UserAccount.id == user_id).with_for_update(key_share=True))
        session = await cls._owned_session(db, session_id, user_id)
        if await cls._active_run(db, session_id) is not None:
            raise ChatHistoryError("session.runAlreadyActive", 409)
        messages = await cls._messages(db, session_id)
        source = await cls.retry_source(
            db,
            session_id=session_id,
            messages=messages,
            message_id=message_id,
        )
        if source is None:
            raise ChatHistoryError("session.retryUnavailable", 409)
        if source.automation_origin:
            await require_group_permission(db, user_id, "automations")
        before_execution = (messages[-1].provider_data or {}).get("_matoloop", {}).get("beforeExecution") is True

        try:
            await cls._delete_message_suffix(db, messages, -1)
            run = await AgentRuntime.retry(db, session, source, before_execution=before_execution)
        except BaseException:
            await db.rollback()
            raise
        return RetryFailedMessageResult(run)

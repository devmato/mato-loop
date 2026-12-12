"""Independent conversation snapshots without copying execution state or grants."""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from copy import deepcopy
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.projection import (
    _PRIVATE_TOOL_RESULT,
    _SUMMARY_EVIDENCE_MARKER,
    CHECKPOINT_HEADER,
    COMPACTION_HEADINGS,
    checkpoint_header,
    shell_job_result_ids,
)
from mato_loop_backend.chat_history import ChatHistoryService
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.files.storage import SessionStorage, SessionStorageError
from mato_loop_backend.media.attachments import AttachmentError, AttachmentService
from mato_loop_backend.memory.episode_indexing import message_search_chunks
from mato_loop_backend.models import (
    ChatSession,
    ContextSummary,
    Message,
    TitleGenerationStatus,
    UserAccount,
)
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session
from mato_loop_backend.sessions.state import session_work_blocked
from mato_loop_backend.settings import InstanceLimits, SettingsStore
from mato_loop_backend.tools.references import is_tool_reference

logger = logging.getLogger(__name__)


def _remap_tool_call_references(calls: list[dict], references: dict[str, str]) -> None:
    for call in calls:
        if not isinstance(call, dict):
            continue
        arguments = call.get("arguments")
        encoded = isinstance(arguments, str)
        if encoded:
            try:
                arguments = json.loads(arguments)
            except ValueError:
                continue
        if not isinstance(arguments, dict):
            continue
        for field, value in arguments.items():
            if is_tool_reference(str(call.get("name") or ""), field, value):
                kind, message_id, index = value.split(":")
                if message_id in references:
                    arguments[field] = f"{kind}:{references[message_id]}:{index}"
        call["arguments"] = json.dumps(arguments, ensure_ascii=True) if encoded else arguments


def _remap_checkpoint_header(content: str, references: dict[str, str]) -> str:
    header = checkpoint_header(content)
    if not header:
        return content
    anchor = header.get("anchorMessageId")
    if isinstance(anchor, str) and anchor in references:
        header["anchorMessageId"] = references[anchor]
    checkpoint = header.get("skillCheckpoint")
    if isinstance(checkpoint, dict) and isinstance(skills := checkpoint.get("skills"), dict):
        # Uncopied results must still be reported as inactive. Keep the saved wire and binding intact.
        checkpoint["skills"] = {references.get(result_id, result_id): call_id for result_id, call_id in skills.items()}
    return CHECKPOINT_HEADER + json.dumps(header, ensure_ascii=False) + "\n" + content.partition("\n")[2]


async def fork_session(
    db: AsyncSession, session_id: UUID, user_id: UUID, *,
    before_commit: Callable[[ChatSession], None] | None = None,
) -> ChatSession:
    # Finish the transaction and file cleanup even when the HTTP request disconnects.
    task = asyncio.create_task(_fork_session(db, session_id, user_id, before_commit=before_commit))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def _fork_session(
    db: AsyncSession, session_id: UUID, user_id: UUID, *,
    before_commit: Callable[[ChatSession], None] | None = None,
) -> ChatSession:
    await db.execute(select(UserAccount.id).where(UserAccount.id == user_id).with_for_update(key_share=True))
    source = await get_owned_session(db, session_id, user_id, for_update=True)
    if source is None:
        raise SessionServiceError(404, "session.notFound")
    if blocked := await session_work_blocked(db, source):
        raise SessionServiceError(409, blocked)
    active_run = await ChatHistoryService._active_run(db, source.id)
    messages = await ChatHistoryService._messages(db, source.id)
    if active_run is not None:
        boundary = next((index for index, message in enumerate(messages)
                         if message.id == active_run.input_message_id), 0)
        messages = messages[:boundary]
    restricted_jobs = shell_job_result_ids(messages)
    summaries = list((await db.scalars(select(ContextSummary).where(ContextSummary.session_id == source.id))).all())
    message_ids = {message.id for message in messages}
    summaries = [summary for summary in summaries if summary.covered_through_message_id in message_ids]
    target = ChatSession(
        id=uuid4(), user_id=user_id, project_id=source.project_id,
        title="Kopie: " + source.title[:233], title_generation_status=TitleGenerationStatus.PENDING.value,
        **{key: deepcopy(getattr(source, key)) for key in (
            "model_config_id", "session_profile", "agent_profile_id", "reasoning_effort", "memory_mode",
            "trust_level", "web_search_policy", "preferred_execution_agent_id", "current_directory",
            "private_integration_data_used",
            "workspace_mode", "coding_workspace",
        )},
    )
    history = sorted([*messages, *summaries], key=lambda item: (item.created_at, item.id))
    # Preserve chronological tie-breaking when several messages share a transaction timestamp.
    ids = {source.id: target.id, **dict(zip((item.id for item in history), sorted(uuid4() for _ in history), strict=True))}
    references = {str(old): str(new) for old, new in ids.items()}
    uuid_pattern = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b")
    storage = SessionStorage()
    limits = await SettingsStore.load(db, InstanceLimits)
    source_files = RootFileService(source.id, project_id=source.project_id, session_storage=storage, user_id=user_id)
    target_files = RootFileService(target.id, project_id=target.project_id, session_storage=storage,
                                  user_id=user_id, user_quota_bytes=limits.user_quota_bytes)
    attachments = AttachmentService(storage)
    imported = {}
    copied_attachments = []
    target_id, project_id = target.id, target.project_id
    commit_attempted = False
    try:
        db.add(target)
        await db.flush()
        await asyncio.to_thread(storage.provision, target.id, target.project_id, user_id=user_id)
        await asyncio.to_thread(target_files.copy_session_from, source_files,
                                excluded_run_id=active_run.id if active_run else None)
        for original in messages:
            data = deepcopy(original.provider_data or {})
            data.pop("continuation_scope", None)
            runtime = data.setdefault("_matoloop", {})
            # Historical run markers keep tool batches ordered; no run records are copied.
            runtime.pop("pendingAttachments", None)
            shell_job_results = runtime.pop("shellJobResults", None)
            runtime.pop("shellJobSessionId", None)
            runtime.pop("shellRequestId", None)
            runtime.pop("shellExecution", None)
            shell_job_update = (
                original.role == "assistant" and runtime.get("origin") == "host"
                and isinstance(shell_job_results, list)
            )
            content = "" if shell_job_update else original.content
            if original.id in restricted_jobs:
                content = _PRIVATE_TOOL_RESULT
                runtime.pop("liveHistoryProjection", None)
            if original.error_code:
                runtime["historicalError"] = {"code": original.error_code, "params": original.error_params}
            tool_calls = deepcopy(original.tool_calls)
            edited_calls = runtime.get("userEditedToolCalls") or {}
            job_calls = {
                call["id"] for call in tool_calls or [] if call.get("id") and (
                    call.get("name") == "shell_job" or (call.get("name") == "call_tool"
                        and isinstance(call.get("arguments"), dict) and call["arguments"].get("name") == "shell_job")
                )
            }
            if job_calls:
                for call in tool_calls or []:
                    if call.get("id") in job_calls:
                        call["arguments"] = {}
                        edited_calls.pop(call["id"], None)
                # Opaque adapter replay can contain a second copy of the arguments.
                data.pop("responses_output_items", None)
            _remap_tool_call_references([
                *(tool_calls or []),
                *(data.get("responses_output_items") or []),
                *({"name": call.get("name"), "arguments": edited_calls[call["id"]]}
                  for call in tool_calls or [] if call.get("id") in edited_calls),
            ], references)
            message = Message(
                id=ids[original.id], session_id=target.id, content=content,
                provider_data=data,
                **{key: deepcopy(getattr(original, key)) for key in (
                    "role", "model_name", "generation_status", "trust_level", "tool_call_id",
                    "source_type", "source_provider", "source_endpoint_id", "public_reasoning", "created_at",
                )},
                tool_calls=tool_calls,
            )
            db.add(message)
            db.add_all(message_search_chunks(message))
            for attachment in original.attachments:
                copied = await asyncio.to_thread(attachments.copy_attachment, attachment, source.id,
                                                 target_files, message.id, imported)
                copied_attachments.append((attachment, copied))
                db.add(copied)
            for action in runtime.get("fileActions", []):
                if not isinstance(action, dict) or action.get("root") != "session":
                    continue
                if action.get("rootIdentity") == str(source.id):
                    action["rootIdentity"] = str(target.id)
                elif copied_file := imported.get((action.get("rootIdentity"), action.get("fileId"), action.get("fileRevision"))):
                    action.update(rootIdentity=str(target.id), fileId=str(copied_file.file_id),
                                  fileRevision=copied_file.revision, path=copied_file.path,
                                  filename=copied_file.path.rsplit("/", 1)[-1])
        attachment_ids = {str(original.id): str(copied.id) for original, copied in copied_attachments}
        for _, copied in copied_attachments:
            for key in ("sourceAttachmentIds", "authorizationSourceAttachmentIds"):
                if key in copied.metadata_json:
                    copied.metadata_json[key] = [attachment_ids.get(value, value) for value in copied.metadata_json[key]]
        await db.flush()
        copied_summaries = []
        headings = {name.casefold() for name in COMPACTION_HEADINGS}
        for original in summaries:
            parts = []
            source_ids = False
            for line in original.content.splitlines(keepends=True):
                heading = line.lstrip("#").strip().strip("*").removesuffix(":").casefold()
                if line.strip() == _SUMMARY_EVIDENCE_MARKER.strip():
                    source_ids = True
                elif heading in headings:
                    source_ids = heading == "source message ids"
                parts.append(uuid_pattern.sub(lambda match: references.get(match[0], match[0]), line) if source_ids else line)
            summary = ContextSummary(
                id=ids[original.id], session_id=target.id,
                covered_through_message_id=ids[original.covered_through_message_id],
                content=_remap_checkpoint_header("".join(parts), references),
                **{key: getattr(original, key) for key in (
                    "estimated_tokens", "model_config_id", "is_fallback", "created_at", "updated_at",
                )},
            )
            db.add(summary)
            copied_summaries.append((summary, ids.get(original.previous_summary_id)))
        await db.flush()
        for summary, previous_id in copied_summaries:
            summary.previous_summary_id = previous_id
        if before_commit is not None:
            # Stage caller-owned state in the same transaction as the snapshot.
            before_commit(target)
            await db.flush()
        commit_attempted = True
        await db.commit()
    except BaseException as exc:
        await db.rollback()
        # A failed COMMIT may have persisted; startup reconciliation resolves leftover trees.
        if not commit_attempted:
            await asyncio.to_thread(storage.remove_session, target_id, project_id)
        if isinstance(exc, (RootFileError, AttachmentError)):
            raise SessionServiceError(409, exc.code) from exc
        if isinstance(exc, (OSError, SessionStorageError)):
            logger.exception("Session fork storage could not be copied")
            raise SessionServiceError(500, "session.storageUnavailable") from exc
        raise
    return target

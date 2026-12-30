from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing, nullcontext
from functools import partial
from typing import Annotated
from uuid import UUID

from anyio import CancelScope
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import Send

from mato_loop_backend.agent.background_compaction import CompactionPreview, background_compactions
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.auth.sessions import require_login_session
from mato_loop_backend.change_events import (
    MAX_BATCH_CHANGES,
    PROJECT_RESOURCES,
    SUMMARY_RESOURCES,
    ChangeBatch,
    ChangeDelivery,
    ChangeSummaries,
    SummaryMap,
    change_events,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, get_db_session
from mato_loop_backend.execution.maintenance import installation_target
from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import Project, UserAccount
from mato_loop_backend.notifications import desktop_pushes
from mato_loop_backend.project_status import project_status_rows
from mato_loop_backend.push_content import notice_snapshot, request_snapshot
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import list_sessions

router = APIRouter(prefix="/events")
logger = logging.getLogger(__name__)


class ChangeStreamResponse(StreamingResponse):
    body_iterator: AsyncGenerator[str]

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            # A failed ASGI send can leave the generator suspended at yield.
            with CancelScope(shield=True):
                await self.body_iterator.aclose()


class ChangeHint(BaseModel):
    resource: str
    insert_only: bool = Field(default=False, alias="insertOnly")
    session_id: UUID | None = Field(default=None, alias="sessionId")
    project_id: UUID | None = Field(default=None, alias="projectId")
    provider_id: UUID | None = Field(default=None, alias="providerId")
    background_compactions: dict[UUID, CompactionPreview | None] = Field(default_factory=dict, alias="backgroundCompactions")
    summary: dict | None = None


def _event(kind: str, hints: list[ChangeHint], cursor: str | None = None) -> str:
    payload = [hint.model_dump(mode="json", by_alias=True, exclude_unset=True) for hint in hints]
    checkpoint = f"id: {cursor}\n" if cursor is not None else ""
    return f"{checkpoint}event: {kind}\ndata: {json.dumps(payload)}\n\n"


def _hint(resource: str, resource_id: UUID | None, user_id: UUID | None = None) -> ChangeHint:
    if user_id is not None and resource in {"all", "background_compaction"}:
        return ChangeHint(resource=resource, sessionId=resource_id,
                          backgroundCompactions=background_compactions.previews(user_id, resource_id))
    if resource.removeprefix("shared_") in {"provider_quota", "provider_quota_connection"}:
        return ChangeHint(resource=resource.removeprefix("shared_"), providerId=resource_id)
    if resource in PROJECT_RESOURCES:
        return ChangeHint(resource=resource, projectId=resource_id)
    if resource in {"execution_agents", "execution_agent_status"}:
        return ChangeHint(resource=resource)
    return ChangeHint(resource=resource, sessionId=resource_id)


async def change_summaries(user_id: UUID, changes: ChangeBatch) -> ChangeSummaries:
    session_ids = sorted({resource_id for resource, resource_id in changes
                          if resource in SUMMARY_RESOURCES and resource != "project_summaries" and resource_id})
    project_ids = {resource_id for resource, resource_id in changes
                   if resource == "project_summaries" and resource_id}
    if not session_ids and not project_ids:
        return {}, {}
    sessions: SummaryMap = dict.fromkeys(map(str, session_ids))
    projects: SummaryMap = dict.fromkeys(map(str, project_ids))
    async with AsyncSessionFactory() as db:
        for start in range(0, len(session_ids), 100):
            result = await list_sessions(
                db, user_id, page_size=100, cursor=None, project_id=None, standalone=False,
                session_ids=session_ids[start:start + 100], include_archived=True, status_only=True,
            )
            sessions.update((item["id"], item) for item in result["items"])
        if project_ids and (await group_access(db, user_id)).allows("projects"):
            rows = await project_status_rows(
                db, Project.user_id == user_id, Project.id.in_(project_ids),
                Project.delete_at.is_(None), Project.archived_at.is_(None),
            )
            projects.update((str(row.id), row.model_dump(mode="json", by_alias=True)) for row in rows)
    return sessions, projects


async def _load_summaries(user_id: UUID, changes: ChangeBatch) -> ChangeSummaries:
    try:
        # Bound DB work and preserve the scoped REST recovery path if it fails.
        async with asyncio.timeout(3):
            return await change_summaries(user_id, changes)
    except Exception:
        # Unenriched hints retain the REST recovery path.
        logger.exception("Failed to build change event summaries")
        return {}, {}


def _summary_hints(changes: ChangeBatch, summaries: ChangeSummaries) -> list[ChangeHint]:
    sessions, projects = summaries
    result = []
    for resource, resource_id in changes:
        if resource not in SUMMARY_RESOURCES:
            continue
        # Coalescing and replay may combine inserts with edits, undo or compaction.
        # A regular messages hint always wins; older clients still see messages.
        inserted = resource == "message_insert"
        if inserted and ("messages", resource_id) in changes:
            continue
        hint = _hint("messages" if inserted else resource, resource_id)
        mapping = projects if resource == "project_summaries" else sessions
        key = str(resource_id)
        if key in mapping:
            hint.summary = mapping[key]
            if (inserted and hint.summary and hint.summary.get("id") == key
                    and hint.summary.get("archived") is False and hint.summary.get("readOnly") is False):
                hint.insert_only = True
        result.append(hint)
    return result


@router.get("")
async def stream_changes(
    request: Request,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> StreamingResponse:
    user_id = user.id
    is_admin = user.is_admin
    token = request.cookies.get(get_runtime_config().session_cookie_name)
    cursor = request.headers.get("last-event-id") or request.query_params.get("cursor")
    update = request.query_params.get("update")
    desktop = request.query_params.get("desktopOwner") == str(user_id)
    login_id = (await require_login_session(db, token)).id if desktop else None
    await db.rollback()

    async def events():
        next_auth_check = time.monotonic() + 15

        async def authorized(*, force: bool = False) -> bool:
            nonlocal next_auth_check, is_admin
            if not force and time.monotonic() < next_auth_check:
                return True
            async with AsyncSessionFactory() as auth_db:
                try:
                    current_user = await require_user(auth_db, token)
                except ApiError:
                    return False
            next_auth_check = time.monotonic() + 15
            is_admin = current_user.is_admin
            return current_user.id == user_id

        async with aclosing(change_events.subscribe(user_id, cursor, is_admin=is_admin)) as stream, (
            desktop_pushes(user_id) if desktop else nullcontext()
        ) as previews:
            next_batch = asyncio.ensure_future(anext(stream))
            next_push = asyncio.create_task(previews.get()) if previews is not None else None
            projecting: tuple[ChangeDelivery, asyncio.Task[ChangeSummaries]] | None = None
            discarded = False
            queued: ChangeDelivery | None = None

            def project(delivery: ChangeDelivery):
                changes = delivery.changes
                return delivery, changes.acquire_projection(partial(_load_summaries, user_id, changes))

            try:
                # Connection metadata is not a change delivery: never advance the replay cursor.
                if update in ("web", "desktop"):
                    try:
                        build = installation_target(update).model_dump()
                    except ApiError:
                        build = None
                    yield f"event: update-target\ndata: {json.dumps(build)}\n\n"
                while next_batch is not None or projecting is not None:
                    await asyncio.wait(
                        [task for task in (next_batch, next_push, projecting[1] if projecting else None) if task is not None],
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    pushing = next_push is not None and next_push.done()
                    if not await authorized(force=pushing):
                        return
                    if pushing:
                        notice = next_push.result()
                        next_push = asyncio.create_task(previews.get())
                        async with AsyncSessionFactory() as preview_db:
                            if notice.request_id:
                                snapshot = await request_snapshot(preview_db, user_id, {notice.request_id})
                            else:
                                snapshot = await notice_snapshot(preview_db, user_id, {notice.notification_id})
                        if snapshot and login_id:
                            payload = snapshot.desktop_payload(login_id, notice.notification_id)
                            yield f"event: desktop-push\ndata: {json.dumps(payload)}\n\n"
                    if discarded and projecting is not None and projecting[1].done():
                        previous, task = projecting
                        previous.changes.release_projection(task)
                        projecting = None
                        discarded = False
                    if next_batch is not None and next_batch.done():
                        try:
                            delivery = next_batch.result()
                        except StopAsyncIteration:
                            next_batch = None
                        else:
                            next_batch = asyncio.ensure_future(anext(stream))
                            changes = delivery.changes
                            if ("all", None) in changes:
                                # Reset covers older hints, but the outstanding task still occupies the slot.
                                discarded = projecting is not None
                                queued = None
                                yield _event("changed", [_hint("all", None, user_id)], delivery.cursor)
                            else:
                                other = [_hint(resource, target, user_id) for resource, target in changes
                                         if resource not in SUMMARY_RESOURCES
                                         and resource not in {"voice_request", "voice_progress", "voice_result"}
                                         and (not resource.startswith("shared_provider_quota") or is_admin)]
                                has_summaries = any(resource in SUMMARY_RESOURCES for resource, _ in changes)
                                if discarded:
                                    other.extend(_summary_hints(changes, ({}, {})))
                                elif projecting is not None and has_summaries:
                                    summaries = ChangeBatch(change for change in changes if change[0] in SUMMARY_RESOURCES)
                                    merged = summaries if queued is None else ChangeBatch(queued.changes | summaries)
                                    if len(merged) > MAX_BATCH_CHANGES:
                                        # Backpressure fallback stays scoped to the affected summaries.
                                        other.extend(_summary_hints(ChangeBatch(projecting[0].changes | merged), ({}, {})))
                                        discarded = True
                                        queued = None
                                    else:
                                        queued = ChangeDelivery(merged, delivery.cursor)
                                elif has_summaries:
                                    # Project the original broker batch so live streams share its task.
                                    projecting = project(delivery)
                                elif queued is not None:
                                    queued = ChangeDelivery(queued.changes, delivery.cursor)
                                elif projecting is not None:
                                    projecting = ChangeDelivery(projecting[0].changes, delivery.cursor), projecting[1]
                                # Fast hints may pass pending summaries, but their IDs must not.
                                checkpoint = delivery.cursor if projecting is None or discarded else None
                                if not other and not has_summaries:
                                    yield _event("keepalive", [], checkpoint)
                                for offset in range(0, len(other), MAX_BATCH_CHANGES):
                                    end = offset + MAX_BATCH_CHANGES
                                    yield _event("changed", other[offset:end], checkpoint if end >= len(other) else None)
                    if not discarded and projecting is not None and projecting[1].done():
                        if not await authorized():
                            return
                        delivery, result = projecting
                        delivery.changes.release_projection(result)
                        projecting = project(queued) if queued is not None else None
                        queued = None
                        summaries = ({}, {}) if result.cancelled() else result.result()
                        yield _event("changed", _summary_hints(delivery.changes, summaries), delivery.cursor)
            finally:
                # Close the iterator only after its outstanding read has finished.
                if next_batch is not None:
                    next_batch.cancel()
                pending = [next_batch] if next_batch is not None else []
                if next_push is not None:
                    next_push.cancel()
                    pending.append(next_push)
                if projecting is not None:
                    delivery, result = projecting
                    if delivery.changes.release_projection(result):
                        pending.append(result)
                with CancelScope(shield=True):
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)

    return ChangeStreamResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })

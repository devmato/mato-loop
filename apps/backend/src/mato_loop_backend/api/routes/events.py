from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import aclosing
from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.change_events import (
    PROJECT_RESOURCES,
    SUMMARY_RESOURCES,
    ChangeBatch,
    ChangeSummaries,
    SummaryMap,
    change_events,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, get_db_session
from mato_loop_backend.models import Project, UserAccount
from mato_loop_backend.project_status import project_status_rows
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import list_sessions

router = APIRouter(prefix="/events")
logger = logging.getLogger(__name__)


class ChangeHint(BaseModel):
    resource: str
    session_id: UUID | None = Field(default=None, alias="sessionId")
    project_id: UUID | None = Field(default=None, alias="projectId")
    summary: dict | None = None


def _event(kind: str, hints: list[ChangeHint]) -> str:
    payload = [hint.model_dump(mode="json", by_alias=True, exclude_unset=True) for hint in hints]
    return f"event: {kind}\ndata: {json.dumps(payload)}\n\n"


def _hint(resource: str, resource_id: UUID | None) -> ChangeHint:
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
        if project_ids:
            rows = await project_status_rows(
                db, Project.user_id == user_id, Project.id.in_(project_ids),
                Project.delete_at.is_(None), Project.archived_at.is_(None),
            )
            projects.update((str(row.id), row.model_dump(mode="json", by_alias=True)) for row in rows)
    return sessions, projects


async def _load_summaries(user_id: UUID, changes: ChangeBatch) -> ChangeSummaries:
    try:
        # Keep a stalled projection from blocking later approvals and questions on this stream.
        async with asyncio.timeout(3):
            return await change_summaries(user_id, changes)
    except Exception:
        # Unenriched hints retain the REST recovery path.
        logger.exception("Failed to build change event summaries")
        return {}, {}


@router.get("")
async def stream_changes(
    request: Request,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> StreamingResponse:
    user_id = user.id
    token = request.cookies.get(get_runtime_config().session_cookie_name)
    await db.rollback()

    async def events():
        next_auth_check = time.monotonic() + 15
        async with aclosing(change_events.subscribe(user_id)) as stream:
            async for changes in stream:
                if time.monotonic() >= next_auth_check:
                    async with AsyncSessionFactory() as auth_db:
                        try:
                            current_user = await require_user(auth_db, token)
                        except ApiError:
                            return
                        if current_user.id != user_id:
                            return
                    next_auth_check = time.monotonic() + 15
                payload = [_hint(resource, resource_id) for resource, resource_id in changes]
                summary_hints = [hint for hint in payload if hint.resource in SUMMARY_RESOURCES]
                other_hints = [hint for hint in payload if hint.resource not in SUMMARY_RESOURCES]
                if other_hints or not changes:
                    yield _event("changed" if changes else "keepalive", other_hints)
                if summary_hints:
                    sessions, projects = await changes.project(partial(_load_summaries, user_id, changes))
                    for hint in summary_hints:
                        if hint.resource == "project_summaries":
                            summaries, target = projects, str(hint.project_id)
                        else:
                            summaries, target = sessions, str(hint.session_id)
                        if target in summaries:
                            hint.summary = summaries[target]
                    yield _event("changed", summary_hints)

    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })

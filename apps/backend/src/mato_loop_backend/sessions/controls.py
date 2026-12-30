"""Owner-scoped session lookups shared by chat, voice and messaging."""

from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ChatSession, Project, UserAccount
from mato_loop_backend.sessions import service
from mato_loop_backend.sessions.contracts import SessionCreateRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.state import (
    archived_session_clause,
    deleted_session_clause,
    project_session_clause,
)

RUN_LABELS = {
    "waiting_approval": "Freigabe offen", "waiting_input": "Rückfrage offen",
    "queued": "In der Warteschlange", "running": "Auftrag läuft",
    "completed": "Abgeschlossen", "failed": "Fehlgeschlagen",
}


def work_query(user_id: UUID, *scope):
    """Only run metadata. Reading a notification neither resolves nor hides a decision."""
    active = AgentRun.status.in_(service.ACTIVE_RUN_STATUSES)
    waiting = AgentRun.status.in_(("waiting_approval", "waiting_input"))
    activity = func.coalesce(AgentRun.completed_at, AgentRun.created_at)
    recent = AgentRun.status.in_(("completed", "failed")) & (activity >= datetime.now(UTC) - timedelta(days=1))
    return select(
        AgentRun.session_id, ChatSession.title, AgentRun.id, AgentRun.status, AgentRun.created_at, AgentRun.completed_at,
    ).join(ChatSession, ChatSession.id == AgentRun.session_id).where(
        ChatSession.user_id == user_id, ChatSession.session_type == "chat", *scope,
        ~deleted_session_clause(), ~archived_session_clause(), project_session_clause(),
        AgentRun.parent_run_id.is_(None), active | recent,
    ).order_by(waiting.desc(), active.desc(), activity.desc(), AgentRun.id.desc())


async def work_rows(db: AsyncSession, user_id: UUID, *scope, limit: int):
    return (await db.execute(work_query(user_id, *scope).limit(limit))).all()


async def work_summary(db: AsyncSession, user_id: UUID) -> str:
    rows = await work_rows(db, user_id, ChatSession.parent_session_id.is_(None), limit=10)
    return '\n'.join(f"{' '.join(row.title.split())[:120]}: {RUN_LABELS[row.status]}" for row in rows) or (
        'Keine offenen Aufgaben oder Ergebnisse aus den letzten 24 Stunden.'
    )


def session_query(user_id, title='', *, project_id=None, exclude=None, since=None):
    activity = service.recent_activity(user_id).label('activity')
    query = select(ChatSession.id, ChatSession.title, Project.name, activity).outerjoin(Project, Project.id == ChatSession.project_id).where(
        ChatSession.user_id == user_id, ChatSession.session_type == 'chat', ChatSession.parent_session_id.is_(None),
        ChatSession.delete_at.is_(None), ChatSession.archived_at.is_(None), Project.delete_at.is_(None), Project.archived_at.is_(None),
        ChatSession.project_id.is_(None) | (Project.user_id == user_id),
        project_session_clause(),
    )
    if project_id:
        query = query.where(Project.id == project_id)
    if title:
        direct = ChatSession.title.icontains(title, autoescape=True)
        contained = func.strpos(func.lower(title), func.lower(ChatSession.title)) > 0
        query = query.where(direct | ((ChatSession.title != '') & contained)).order_by(
            (func.lower(ChatSession.title) == func.lower(title)).desc(), direct.desc())
    elif exclude:
        query = query.where(ChatSession.id != exclude)
    if since is not None:
        query = query.where(activity >= since)
    return query.order_by(activity.desc(), ChatSession.id.desc())


async def find_sessions(db, user_id, title='', *, project_id=None, exclude=None, limit=10, since=None):
    query = session_query(user_id, title, project_id=project_id, exclude=exclude, since=since)
    rows = (await db.scalars(query.with_only_columns(ChatSession).limit(limit))).all()
    if not title:
        return rows
    exact = [row for row in rows if row.title.casefold() == title.casefold()]
    return exact or [row for row in rows if title.casefold() in row.title.casefold()] or rows


async def _identity(_db: AsyncSession, session: ChatSession, **kwargs) -> dict:
    return {"id": session.id}


duplicate_submission = partial(service.duplicate_submission_response, session_serializer=_identity, message_serializer=message_payload)


async def create_chat(
    db: AsyncSession, user: UserAccount, *, project_id: UUID | None = None,
    creation_id: UUID | None = None, agent_profile_id: UUID | None = None,
) -> UUID:
    result = await service.create_session(
        SessionCreateRequest(content=None, project_id=project_id, agent_profile_id=agent_profile_id), user, db, creation_id=creation_id,
        attachments=None, storage_factory=SessionStorage, session_serializer=_identity,
        message_serializer=message_payload, commit=False,
        duplicate_submission=duplicate_submission,
    )
    return result["session"]["id"]

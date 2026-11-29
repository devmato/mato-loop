"""Shared project status projection for REST and change events."""

from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import ChatSession, Message, Project
from mato_loop_backend.sessions.service import unread_response_clause
from mato_loop_backend.sessions.state import deleted_session_clause


class ProjectStatusResponse(BaseModel):
    id: UUID
    session_count: int = Field(alias="sessionCount")
    has_unread_messages: bool = Field(alias="hasUnreadMessages")


def unread_project_sessions(*, live_project: bool = False):
    return select(ChatSession.id).join(Message, Message.session_id == ChatSession.id).where(
        ChatSession.project_id == Project.id, ChatSession.user_id == Project.user_id,
        ChatSession.parent_session_id.is_(None), ChatSession.archived_at.is_(None),
        ChatSession.delete_at.is_(None) if live_project else ~deleted_session_clause(),
        unread_response_clause(),
        or_(ChatSession.last_read_at.is_(None), Message.created_at > ChatSession.last_read_at),
    ).correlate(Project).exists()


async def project_status_rows(db: AsyncSession, *filters) -> list[ProjectStatusResponse]:
    session_count = select(func.count()).select_from(ChatSession).where(
        ChatSession.project_id == Project.id, ChatSession.user_id == Project.user_id,
        ChatSession.parent_session_id.is_(None), ChatSession.delete_at.is_(None),
    ).correlate(Project).scalar_subquery()
    rows = (await db.execute(
        select(Project.id, session_count, unread_project_sessions(live_project=True))
        .where(*filters).order_by(Project.updated_at.desc(), Project.id.desc())
    )).all()
    return [ProjectStatusResponse(id=project_id, sessionCount=count, hasUnreadMessages=unread)
            for project_id, count, unread in rows]

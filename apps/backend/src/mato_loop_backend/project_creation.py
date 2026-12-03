from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import Project


async def persist_project(db: AsyncSession, *, user_id: UUID, name: str, **settings) -> Project:
    project = Project(user_id=user_id, name=name, **settings)
    db.add(project)
    await db.commit()
    return project

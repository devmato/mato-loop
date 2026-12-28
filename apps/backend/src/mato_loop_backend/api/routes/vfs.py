"""Owner operations for the personal file tree, independent of chat navigation."""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.file_content import bound_tree
from mato_loop_backend.api.workspace_service import _context_error
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.files.vfs import VFS, StorageSettings
from mato_loop_backend.models import ChatSession, UserAccount
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session
from mato_loop_backend.settings import InstanceLimits, SettingsStore


async def _errors() -> AsyncIterator[None]:
    try:
        yield
    except RootFileError as exc:
        raise _context_error(exc) from exc


router = APIRouter(prefix='/vfs', dependencies=[Depends(_errors)])
User = Annotated[UserAccount, Depends(require_user)]
Db = Annotated[AsyncSession, Depends(get_db_session)]


class Directory(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: UUID = Field(alias='sessionId')
    path: str = Field(pattern='^/', max_length=4096)
    binding: str = Field(min_length=64, max_length=64)


@router.get('/settings')
async def settings(user: User, db: Db) -> dict:
    value = await SettingsStore.load(db, StorageSettings, user_id=user.id)
    return {**value.model_dump(by_alias=True, exclude={'drive_binding'}), 'binding': value.binding(user.id)}


@router.put('/settings')
async def save_settings(value: StorageSettings, user: User, db: Db) -> dict:
    if value.integration_id:
        tree = VFS(db, user.id, value, await SettingsStore.load(db, InstanceLimits))
        value.drive_binding = await tree.adapter.mount_binding()
    await SettingsStore.save(db, value, user_id=user.id)
    await db.commit()
    return {**value.model_dump(by_alias=True, exclude={'drive_binding'}), 'binding': value.binding(user.id)}


async def _session(db: AsyncSession, user: UserAccount, session_id: UUID) -> ChatSession:
    try:
        session = await get_owned_session(db, session_id, user.id)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code) from exc
    if session is None:
        raise ApiError(404, 'session.notFound')
    return session


@router.get('/directory')
async def directory(user: User, db: Db, session_id: Annotated[UUID, Query(alias='sessionId')]) -> dict:
    session = await _session(db, user, session_id)
    value = await SettingsStore.load(db, StorageSettings, user_id=user.id)
    tree = VFS(db, user.id, value, await SettingsStore.load(db, InstanceLimits), session=session)
    return {'path': tree.directory, 'binding': tree.binding}


@router.put('/directory')
async def change_directory(payload: Directory, user: User, db: Db) -> dict:
    tree = await bound_tree(db, user.id, payload.binding)
    tree.session = await _session(db, user, payload.session_id)
    await tree.chdir(await tree.resolve(payload.path))
    await db.commit()
    return {'path': tree.directory, 'binding': tree.binding}

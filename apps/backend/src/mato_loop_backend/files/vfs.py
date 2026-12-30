"""Resolve owner-bound mounts. Session files never use the selected personal provider."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.files.adapters import (
    SessionStorageAdapter,
    StorageAdapter,
    copy_file,
    entry,
    page,
)
from mato_loop_backend.files.service import RootFileError, RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project
from mato_loop_backend.sessions.state import (
    deleted_session_clause,
    permitted_owners,
    project_session_clause,
)
from mato_loop_backend.settings import InstanceLimits, SettingsStore
from mato_loop_backend.settings.models import SettingsDocument, SettingsScope

if TYPE_CHECKING:
    from mato_loop_backend.tools.context import ToolContext

_MOUNTS = ('Sessions', 'Projekte')
_RESERVED = {name.casefold() for name in _MOUNTS}
# Both adapters materialize one bounded file, never a recursive remote tree.
MAX_VFS_BYTES = 64 * 1024 * 1024


class StorageSettings(SettingsDocument):
    settings_key = 'personal-storage'
    settings_scope = SettingsScope.USER
    model_config = ConfigDict(extra='forbid', populate_by_name=True)
    provider: Literal['builtin', 'onedrive'] = 'builtin'
    integration_id: UUID | None = Field(default=None, alias='integrationId')
    folder: str = Field(default='/', min_length=1, max_length=1024)
    drive_binding: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')

    @model_validator(mode='after')
    def validate_store(self) -> Self:
        if (self.provider == 'onedrive') != (self.integration_id is not None):
            raise ValueError('OneDrive requires a connection')
        if self.provider == 'builtin' and (self.folder != '/' or self.drive_binding):
            raise ValueError('Built-in storage has no folder selection')
        if self.folder != '/':
            try:
                _parts(self.folder, absolute=True)
            except RootFileError as exc:
                raise ValueError('Invalid storage folder') from exc
        return self

    def binding(self, owner: UUID) -> str:
        return hashlib.sha256(f'{owner}:{self.model_dump_json()}'.encode()).hexdigest()


def _parts(path: str, *, absolute: bool) -> tuple[str, ...]:
    if absolute and path == '/' or not absolute and path == '.':
        return ()
    if not path or len(path) > 4096 or path.startswith('/') != absolute or path == '/.':
        raise RootFileError('file.invalidPath', 'Invalid virtual path')
    return RootFileService._parts(path.removeprefix('/'))


def _id(part: str) -> UUID:
    try:
        value = UUID(part)
    except ValueError as exc:
        raise RootFileError('file.pathNotFound', 'Unknown mount') from exc
    if str(value) != part:
        raise RootFileError('file.pathNotFound', 'Noncanonical mount')
    return value


def _mount(session: ChatSession) -> str:
    if session.project_id:
        return f'/Projekte/{session.project_id}/{session.id}'
    return f'/Sessions/{session.id}'


@dataclass(frozen=True, slots=True)
class Target:
    path: str
    kind: Literal['session', 'personal', 'virtual']
    relative: str
    binding: str
    session_id: UUID | None = None
    project_id: UUID | None = None


def _folder(name: str, path: str, **ids: str) -> dict:
    return {**entry(path, 'directory', None, None), 'name': name, 'system': True, **ids}


async def rebase_directories(
    db: AsyncSession, owner: UUID, source: str, destination: str | None, *,
    session_id: UUID | None = None, binding: str | None = None,
) -> None:
    """Follow a moved folder only on its original mount. Deletion restores the session default."""
    if (session_id is None) == (binding is None):
        raise ValueError('Specify exactly one storage root')
    saved = ChatSession.files_directory
    key = 'relative' if session_id else 'path'
    path = saved[key].astext
    rows = await db.scalars(select(ChatSession).where(
        ChatSession.user_id == owner,
        ChatSession.id == session_id if session_id else saved['binding'].astext == binding,
        or_(path == source, path.startswith(source + '/', autoescape=True)),
    ).order_by(ChatSession.id).with_for_update())
    for session in rows:
        current = session.files_directory
        if not current or key not in current:
            continue
        session.files_directory = None if destination is None else {
            **current, key: destination + current[key][len(source):],
        }


class VFS:
    def __init__(
        self, db: AsyncSession, user_id: UUID, settings: StorageSettings, limits: InstanceLimits,
        *, session: ChatSession | None = None, context: ToolContext | None = None,
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.session = session
        self.context = context
        self.settings = settings
        self.binding = settings.binding(user_id)
        self.integration_id = settings.integration_id
        self.limits = limits
        self.storage = context.root_files.session_storage if context else SessionStorage()
        self.adapter: StorageAdapter
        if self.integration_id:
            from mato_loop_backend.integrations.microsoft365.storage import DriveStorage
            self.adapter = DriveStorage(db, user_id, self.integration_id, settings.folder,
                                        expected_binding=settings.drive_binding)
        else:
            from mato_loop_backend.files.personal import PersonalStorage
            self.adapter = PersonalStorage(self.storage, user_id, limits.user_quota_bytes)

    @classmethod
    async def for_tools(cls, context: ToolContext) -> Self:
        owner = context.session.user_id
        if context.session.parent_session_id is not None:
            raise RootFileError('permission.denied', 'Delegation does not grant personal file access')
        settings = await SettingsStore.load(context.db, StorageSettings, user_id=owner)
        limits = await SettingsStore.load(context.db, InstanceLimits)
        return cls(context.db, owner, settings, limits, session=context.session, context=context)

    @property
    def directory(self) -> str:
        if self.session is None:
            raise RootFileError('file.sessionRequired', 'No active session')
        saved = self.session.files_directory
        if not saved:
            return _mount(self.session)
        if 'relative' in saved:
            return _mount(self.session) + '/' + saved['relative']
        if saved.get('binding') not in (None, self.binding):
            raise RootFileError('file.changed', 'Select a directory on the current storage')
        return saved['path']

    def _sessions(self, project_id: UUID | None):
        statement = select(ChatSession).where(
            ChatSession.user_id == self.user_id, ~deleted_session_clause(), project_session_clause(),
            ChatSession.project_id == project_id, ChatSession.session_type == 'chat',
        )
        if self.context:
            active = self.context.session
            allowed = ChatSession.id == active.id
            if project_id is not None and active.project_id == project_id:
                other = or_(ChatSession.parent_session_id.is_(None), ChatSession.parent_session_id == active.id)
                if self.context.model_trust_level == 'public':
                    other &= ChatSession.trust_level == 'public'
                allowed |= other
            return statement.where(allowed)
        return statement.where(ChatSession.parent_session_id.is_(None))

    def _projects(self):
        query = select(Project).where(Project.user_id == self.user_id, Project.delete_at.is_(None),
                                      Project.user_id.in_(permitted_owners("projects")))
        if self.context:
            query = query.where(Project.id == self.context.session.project_id)
        return query

    async def resolve(self, path: str) -> Target:
        if not path.startswith('/'):
            suffix = _parts(path, absolute=False)
            path = self.directory.rstrip('/') + '/' + '/'.join(suffix) if suffix else self.directory
        parts = _parts(path, absolute=True)
        if parts[:2] == ('Sessions', 'current') and self.session is not None:
            path = '/'.join((_mount(self.session), *parts[2:]))
            parts = _parts(path, absolute=True)
        if not parts or parts[0].casefold() not in _RESERVED:
            return Target(path, 'personal', '/'.join(parts) or '.', self.binding)
        if parts[0] not in _MOUNTS:
            raise RootFileError('file.rootMutationForbidden', 'Reserved mount name')
        if len(parts) == 1:
            return Target(path, 'virtual', '.', self.binding)
        project_id = _id(parts[1]) if parts[0] == 'Projekte' else None
        if project_id and len(parts) == 2:
            if await self.db.scalar(self._projects().where(Project.id == project_id)) is None:
                raise RootFileError('file.pathNotFound', 'Unknown project')
            return Target(path, 'virtual', '.', self.binding, project_id=project_id)
        index = 2 if project_id else 1
        session_id = _id(parts[index])
        if self.session is None or session_id != self.session.id or project_id != self.session.project_id:
            query = self._sessions(project_id).where(ChatSession.id == session_id)
            if await self.db.scalar(query) is None:
                raise RootFileError('file.pathNotFound', 'Unknown session')
        return Target(path, 'session', '/'.join(parts[index+1:]) or '.', self.binding, session_id, project_id)

    async def recheck(self, target: Target) -> None:
        settings = await SettingsStore.load(self.db, StorageSettings, user_id=self.user_id)
        if settings.binding(self.user_id) != target.binding or await self.resolve(target.path) != target:
            raise RootFileError('file.changed', 'Storage target changed')
        if self.session is not None:
            row = (await self.db.execute(select(ChatSession.project_id, ChatSession.files_directory).where(
                ChatSession.id == self.session.id, ChatSession.user_id == self.user_id, ~deleted_session_clause(),
                project_session_clause(),
            ))).one_or_none()
            if row is None or tuple(row) != (self.session.project_id, self.session.files_directory):
                raise RootFileError('file.changed', 'Session target changed')

    async def authorize_drive(self, context: ToolContext, target: Target, write: bool):
        if self.integration_id and target.kind == 'personal':
            return await self.adapter.authorize(context, target.relative, write)
        return None

    def _session_files(self, target: Target) -> RootFileService:
        if self.context and target.session_id == self.context.session.id:
            return self.context.root_files
        return RootFileService(
            target.session_id, project_id=target.project_id, session_storage=self.storage,
            user_id=self.user_id, user_quota_bytes=self.limits.user_quota_bytes,
            max_editable_text_bytes=self.limits.max_editable_text_bytes,
        )

    @staticmethod
    def mounts() -> list[dict]:
        return [_folder(name, '/' + name) for name in _MOUNTS]

    def storage_for(self, target: Target) -> StorageAdapter:
        if target.kind == 'session':
            return SessionStorageAdapter(self._session_files(target))
        if target.kind != 'personal':
            raise RootFileError('file.rootMutationForbidden', 'Virtual folders have no physical storage')
        return self.adapter

    async def list(self, path: str, offset: int = 0, limit: int = 1000) -> dict:
        target = await self.resolve(path)
        if target.kind == 'virtual':
            if target.path == '/Projekte':
                projects = await self.db.scalars(self._projects().order_by(Project.name, Project.id))
                return page([_folder(str(p.id) if self.context else p.name, f'/Projekte/{p.id}', projectId=str(p.id))
                             for p in projects], offset, limit)
            sessions = await self.db.scalars(self._sessions(target.project_id).order_by(ChatSession.title, ChatSession.id))
            return page([_folder(str(s.id) if self.context else s.title, _mount(s), sessionId=str(s.id),
                         **({'projectId': str(s.project_id)} if s.project_id else {})) for s in sessions], offset, limit)
        root = target.path == '/'
        items = self.mounts() if root else []
        try:
            result = await self.storage_for(target).list(target.relative, 0 if root else offset,
                                                         offset + limit + len(_MOUNTS) if root else limit)
        except RootFileError as exc:
            if not root or not self.integration_id or self.context:
                raise
            return {**page(items, offset, limit), 'storageError': exc.code}
        for item in result['entries']:
            name = item['name']
            if root and name.casefold() in _RESERVED:
                continue
            if len(_parts(name, absolute=False)) != 1:
                raise RootFileError('file.invalidPath', 'Invalid child name')
            items.append({**item, 'system': False, 'path': target.path.rstrip('/') + '/' + name})
        return page(items, offset, limit) if root else {**result, 'entries': items}

    async def stat(self, path: str) -> dict:
        target = await self.resolve(path)
        if target.kind == 'virtual' or path == '/':
            return _folder(path.rsplit('/', 1)[-1], path)
        return {**await self.adapter.stat(self._personal(target)), 'path': target.path}

    async def chdir(self, target: Target) -> None:
        if self.session is None:
            raise RootFileError('file.sessionRequired', 'No active session')
        if target.kind == 'personal':
            saved = {'binding': target.binding, 'path': target.path}
        elif target.kind == 'session' and target.session_id == self.session.id:
            saved = None if target.relative == '.' else {'relative': target.relative}
        else:
            raise RootFileError('file.rootMutationForbidden', 'Select a personal or current-session directory')
        if (await self.storage_for(target).stat(target.relative))['kind'] != 'directory':
            raise RootFileError('file.directoryNotFound', 'Not a directory')
        await self.recheck(target)
        self.session.files_directory = saved
        await self.db.flush()

    @staticmethod
    def _personal(target: Target) -> str:
        if target.kind != 'personal' or target.relative == '.':
            raise RootFileError('file.rootMutationForbidden', 'Not a personal file path')
        return target.relative

    async def protect_editor(self, *targets: Target) -> None:
        if not self.context:
            return
        message = await self.db.scalar(select(Message).join(AgentRun, AgentRun.input_message_id == Message.id)
                                       .where(AgentRun.id == self.context.run_id))
        metadata = message.provider_data if message is not None else None
        active = (metadata or {}).get('_matoloop', {}).get('activeFile')
        if not isinstance(active, dict) or active.get('root') != 'vfs':
            return
        for target in targets:
            if active['path'] == target.path or active['path'].startswith(target.path + '/'):
                if active.get('rootIdentity') != self.binding:
                    raise RootFileError('file.changed', 'Active file belongs to another storage')
                if active.get('dirty'):
                    raise RootFileError('file.activeDirty', 'Active file has unsaved changes')

    async def read(self, path: str, limit: int) -> bytes:
        return await self.adapter.read(self._personal(await self.resolve(path)), min(limit, MAX_VFS_BYTES))

    async def write(self, path: str, data: bytes, expected: str | None = None) -> None:
        target = await self.resolve(path)
        if len(data) > min(MAX_VFS_BYTES, self.limits.max_upload_bytes):
            raise RootFileError('file.tooLarge', 'File exceeds the upload limit')
        await self.protect_editor(target)
        await self.adapter.write(self._personal(target), data, expected)

    async def mkdir(self, path: str) -> None:
        await self.adapter.mkdir(self._personal(await self.resolve(path)))

    async def delete(self, path: str, recursive: bool) -> None:
        target = await self.resolve(path)
        await self.protect_editor(target)
        await self.adapter.delete(self._personal(target), recursive)
        await rebase_directories(self.db, self.user_id, target.path, None, binding=self.binding)

    async def move(self, source: str, destination: str) -> None:
        src, dst = await self.resolve(source), await self.resolve(destination)
        await self.protect_editor(src, dst)
        await self.adapter.move(self._personal(src), self._personal(dst))
        await rebase_directories(self.db, self.user_id, src.path, dst.path, binding=self.binding)

    async def transfer(self, src: Target, dst: Target, move: bool) -> None:
        if src.relative == '.' or dst.relative == '.':
            raise RootFileError('file.rootMutationForbidden', 'Not a transferable file')
        if self.context and any(t.kind == 'session' and t.session_id != self.context.session.id for t in (src, dst)):
            raise RootFileError('permission.denied', 'Cannot transfer files of another session')
        if move:
            if src.kind != dst.kind or src.session_id != dst.session_id or src.binding != dst.binding:
                raise RootFileError('file.crossBoundaryMoveUnavailable', 'Cannot move between storage roots')
            if src.kind == 'session':
                await self.storage_for(src).move(src.relative, dst.relative)
                await rebase_directories(self.db, self.user_id, src.relative, dst.relative, session_id=src.session_id)
            else:
                await self.move(src.path, dst.path)
            return

        async def before_write() -> None:
            await self.recheck(dst)
            await self.protect_editor(dst)

        await copy_file(self.storage_for(src), src.relative, self.storage_for(dst), dst.relative,
                        min(MAX_VFS_BYTES, self.limits.max_upload_bytes), before_write=before_write)

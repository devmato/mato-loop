"""Locked-device voice access, never a browser login."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.assistant import AssistantSettings
from mato_loop_backend.models import Credential, LoginSession
from mato_loop_backend.settings import SettingsStore

KIND = 'ios.carplay.v2'
LIFETIME = timedelta(days=7)


async def active_grant(db: AsyncSession, grant_id: UUID, *, lock: bool = False) -> Credential | None:
    record = await db.get(Credential, grant_id, populate_existing=True, with_for_update=lock)
    if not record or record.kind != KIND or not record.user_id:
        return None
    login = await db.get(LoginSession, UUID(record.metadata_json['loginId']), populate_existing=True)
    now = datetime.now(UTC)
    if (record.created_at + LIFETIME <= now or not login or login.scope != 'browser'
            or login.user_id != record.user_id or login.expires_at <= now):
        return None
    return record


async def bound_grant(db: AsyncSession, grant_id: UUID, user_id: UUID, *, lock: bool) -> Credential | None:
    record = await active_grant(db, grant_id, lock=lock)
    if not record or record.user_id != user_id:
        return None
    settings = await SettingsStore.load(db, AssistantSettings, user_id=user_id)
    return record if record.metadata_json['sessionId'] == str(settings.session_id) else None

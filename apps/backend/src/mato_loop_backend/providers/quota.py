from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.credentials import load_credential
from mato_loop_backend.change_events import change_events
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import Credential, ProviderQuotaRecord, UserAccount
from mato_loop_backend.settings.models import LlmProviderConfig

QUOTA_FRESHNESS = timedelta(seconds=30)
_LIMIT = 128
logger = logging.getLogger(__name__)


class QuotaWindow(BaseModel):
    remaining_percent: int = Field(ge=0, le=100, serialization_alias="remainingPercent")
    window_seconds: int | None = Field(serialization_alias="windowSeconds")
    reset_at: int | None = Field(serialization_alias="resetAt")


class QuotaSnapshot(BaseModel):
    windows: list[QuotaWindow]
    observed_at: datetime = Field(serialization_alias="observedAt")


class ProviderQuota(QuotaSnapshot):
    stale: bool
    fresh_until: datetime = Field(serialization_alias="freshUntil")


@dataclass(frozen=True, slots=True)
class QuotaConnection:
    provider_id: UUID
    credential_id: UUID
    owner_id: UUID | None
    revision: str

    @classmethod
    def from_credential(cls, provider_id: UUID, credential: Credential) -> QuotaConnection:
        return cls(provider_id, credential.id, credential.user_id, (credential.metadata_json or {}).get("quotaRevision", ""))


QuotaFetcher = Callable[[QuotaConnection], Awaitable[QuotaSnapshot | None]]
_in_flight: dict[QuotaConnection, asyncio.Task[bool]] = {}
_deferred: dict[QuotaConnection, asyncio.Task[None]] = {}
_failures: OrderedDict[QuotaConnection, float] = OrderedDict()


def publish_quota_change(owner_id: UUID | None, provider_id: UUID, *, connection_changed: bool = False) -> None:
    resource = "provider_quota_connection" if connection_changed else "provider_quota"
    if owner_id is None:
        resource = f"shared_{resource}"
    change_events.publish(owner_id, {(resource, provider_id)}, admin_only=owner_id is None)


async def visible_quota_connection(
    db: AsyncSession, provider: LlmProviderConfig, user: UserAccount,
) -> QuotaConnection | None:
    if not provider.enabled or provider.credential_id is None:
        return None
    if provider.owner_id is None:
        if not user.is_admin:
            return None
    elif provider.owner_id != user.id:
        return None
    credential = await load_credential(db, provider.credential_id, owner_id=provider.owner_id, populate_existing=True)
    return QuotaConnection.from_credential(provider.id, credential) if credential is not None else None


async def read_quota(db: AsyncSession, connection: QuotaConnection) -> QuotaSnapshot | None:
    row = await db.scalar(select(ProviderQuotaRecord).where(
        ProviderQuotaRecord.provider_id == connection.provider_id,
        ProviderQuotaRecord.credential_id == connection.credential_id,
        ProviderQuotaRecord.connection_revision == connection.revision,
    ))
    if row is None:
        return None
    return QuotaSnapshot(windows=row.windows, observed_at=row.observed_at)


def display_quota(snapshot: QuotaSnapshot | None, *, refresh_failed: bool = False) -> ProviderQuota | None:
    if snapshot is None:
        return None
    now = datetime.now(UTC)
    windows = [window for window in snapshot.windows if window.reset_at is None or window.reset_at > now.timestamp()]
    return ProviderQuota(
        windows=windows,
        observed_at=snapshot.observed_at,
        fresh_until=snapshot.observed_at + QUOTA_FRESHNESS,
        stale=refresh_failed or now >= snapshot.observed_at + QUOTA_FRESHNESS or not windows,
    )


async def record_quota(connection: QuotaConnection, observation: QuotaSnapshot) -> None:
    async with AsyncSessionFactory() as db:
        # Serialize writes with connection replacement and reject observations from old credentials.
        credential = await db.scalar(select(Credential).where(
            Credential.id == connection.credential_id, Credential.user_id == connection.owner_id,
        ).with_for_update())
        if credential is None or QuotaConnection.from_credential(connection.provider_id, credential) != connection:
            return
        statement = insert(ProviderQuotaRecord).values(
            provider_id=connection.provider_id,
            credential_id=connection.credential_id,
            connection_revision=connection.revision,
            observed_at=observation.observed_at,
            windows=[window.model_dump(mode="json") for window in observation.windows],
        )
        saved = await db.scalar(statement.on_conflict_do_update(
            index_elements=[ProviderQuotaRecord.provider_id],
            set_={field: statement.excluded[field] for field in (
                "credential_id", "connection_revision", "observed_at", "windows",
            )},
            where=(ProviderQuotaRecord.credential_id != connection.credential_id)
            | (ProviderQuotaRecord.connection_revision != connection.revision)
            | (ProviderQuotaRecord.observed_at < observation.observed_at),
        ).returning(ProviderQuotaRecord.provider_id))
        await db.commit()
    if saved is not None:
        _failures.pop(connection, None)
        publish_quota_change(connection.owner_id, connection.provider_id)


async def observe_quota(connection: QuotaConnection, observation: QuotaSnapshot) -> None:
    try:
        await record_quota(connection, observation)
    except Exception:
        # A quota write must not interrupt the model response.
        logger.debug("Provider quota observation could not be stored", exc_info=True)


async def _refresh(connection: QuotaConnection, fetch: QuotaFetcher) -> bool:
    try:
        observation = await fetch(connection)
        if observation is not None:
            await record_quota(connection, observation)
            return True
    except Exception:
        logger.debug("Provider quota refresh failed")
    finally:
        _in_flight.pop(connection, None)
    first_failure = connection not in _failures
    _failures[connection] = monotonic() + 10
    _failures.move_to_end(connection)
    if len(_failures) > _LIMIT:
        _failures.popitem(last=False)
    if first_failure:
        publish_quota_change(connection.owner_id, connection.provider_id)
    return False


async def _refresh_once(connection: QuotaConnection, fetch: QuotaFetcher, *, force: bool = False) -> bool:
    task = _in_flight.get(connection)
    if task is None:
        if len(_in_flight) >= _LIMIT or (not force and _failures.get(connection, 0) > monotonic()):
            return False
        task = _in_flight[connection] = asyncio.create_task(_refresh(connection, fetch))
    return await asyncio.shield(task)


async def load_quota(connection: QuotaConnection, fetch: QuotaFetcher, *, force: bool = False) -> ProviderQuota | None:
    async with AsyncSessionFactory() as db:
        snapshot = await read_quota(db, connection)
    # A provider may still report a just-expired window. Avoid fetching again
    # on every change notification while the observation itself is fresh.
    if (not force and snapshot is not None and connection not in _failures
            and datetime.now(UTC) < snapshot.observed_at + QUOTA_FRESHNESS):
        return display_quota(snapshot)
    refreshed = await _refresh_once(connection, fetch, force=force)
    async with AsyncSessionFactory() as db:
        latest = await read_quota(db, connection)
    return display_quota(latest, refresh_failed=not refreshed and latest == snapshot)


def schedule_quota_refresh(connection: QuotaConnection, fetch: QuotaFetcher) -> None:
    if connection in _deferred or len(_deferred) >= _LIMIT:
        return

    async def refresh_when_due() -> None:
        try:
            async with AsyncSessionFactory() as db:
                previous = await read_quota(db, connection)
            if previous is not None:
                await asyncio.sleep(max(0, (previous.observed_at + QUOTA_FRESHNESS - datetime.now(UTC)).total_seconds()))
                async with AsyncSessionFactory() as db:
                    if await read_quota(db, connection) != previous:
                        return
            await _refresh_once(connection, fetch)
        except Exception:
            logger.debug("Deferred provider quota refresh failed", exc_info=True)
        finally:
            _deferred.pop(connection, None)

    _deferred[connection] = asyncio.create_task(refresh_when_due())

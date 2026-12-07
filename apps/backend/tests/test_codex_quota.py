import asyncio
import os
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.routes import providers as routes
from mato_loop_backend.change_events import ChangeEventBroker
from mato_loop_backend.db.session import AsyncSessionFactory, engine, get_db_session
from mato_loop_backend.models import Credential, UserAccount
from mato_loop_backend.providers import quota
from mato_loop_backend.providers.codex import quota as codex_quota
from mato_loop_backend.security import require_user
from mato_loop_backend.settings import AiSettings
from mato_loop_backend.settings.models import LlmProviderConfig


@pytest.mark.parametrize(
    ("admin", "shared", "mismatched_credential", "enabled", "allowed"),
    [
        (False, False, False, True, True),
        (True, True, False, True, True),
        (False, True, False, True, False),
        (True, False, True, True, False),
        (True, False, False, False, False),
    ],
)
async def test_quota_auth_and_owner_scope(monkeypatch, admin, shared, mismatched_credential, enabled, allowed):
    user = UserAccount(id=uuid4(), is_admin=admin)
    owner_id = None if shared else user.id
    credential = Credential(id=uuid4(), user_id=uuid4() if mismatched_credential else owner_id, kind="codex-oauth")
    provider = LlmProviderConfig(
        name="Codex", adapter_type="openai-codex", owner_id=owner_id,
        credential_id=credential.id, enabled=enabled,
    )
    monkeypatch.setattr(routes, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider])))
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    load = AsyncMock(return_value=None)
    monkeypatch.setattr(routes, "load_quota", load)

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db_session] = lambda: db
    path = f"/providers/{provider.id}/quota"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 401
        app.dependency_overrides[require_user] = lambda: user
        response = await client.get(path, params={"refresh": True})

    assert (response.status_code, response.json()) == (200, None)
    if allowed:
        load.assert_awaited_once_with(
            quota.QuotaConnection.from_credential(provider.id, credential), codex_quota.fetch_quota, force=True,
        )
    else:
        load.assert_not_awaited()


def test_pro_quota_omits_five_hour_window():
    snapshot = codex_quota._parse_quota({
        "plan_type": "pro",
        "rate_limit": {
            "primary_window": {"used_percent": 25, "limit_window_seconds": 18000},
            "secondary_window": {"used_percent": 47, "limit_window_seconds": 604800},
        },
    }, None)
    assert [(window.window_seconds, window.remaining_percent) for window in snapshot.windows] == [(604800, 53)]


@pytest.mark.skipif(os.getenv("MATO_LOOP_QUOTA_INTEGRATION") != "1", reason="requires migrated PostgreSQL")
async def test_live_quota_updates_rest_snapshot_and_survives_reopen(monkeypatch):
    broker = ChangeEventBroker()
    monkeypatch.setattr(quota, "change_events", broker)
    user = UserAccount(id=uuid4(), username=f"quota-test-{uuid4()}")
    credential = Credential(
        id=uuid4(), user_id=user.id, kind="codex-oauth", label="Quota test", encrypted_payload=b"fixture",
    )
    connection = quota.QuotaConnection.from_credential(uuid4(), credential)
    async with AsyncSessionFactory() as db:
        db.add(user)
        await db.flush()
        db.add(credential)
        await db.commit()
    try:
        initial = codex_quota.quota_from_headers({"x-codex-primary-used-percent": "25"})
        update = codex_quota.quota_from_event({"rate_limits": {
            "primary": {"used_percent": 35, "window_minutes": 10080},
            "secondary": {"used_percent": 10, "reset_at": int(datetime.now(UTC).timestamp()) - 1},
        }})
        assert initial is not None and update is not None
        now = datetime.now(UTC)
        initial.observed_at = now - timedelta(seconds=2)
        update.observed_at = now - timedelta(seconds=1)
        fetch = AsyncMock(side_effect=httpx.ConnectError("fixture"))
        async with aclosing(broker.subscribe(user.id)) as stream:
            await anext(stream)
            await quota.record_quota(connection, initial)
            first = await asyncio.wait_for(anext(stream), 1)
            assert first.changes == {("provider_quota", connection.provider_id)}
            await quota.record_quota(connection, update)
            await quota.record_quota(connection, initial)
        # Reopen all database connections; no in-memory quota value is available to the reader.
        await engine.dispose()
        loaded = await quota.load_quota(connection, fetch, force=True)
        assert (loaded.stale, [window.remaining_percent for window in loaded.windows]) == (True, [65])

        async with AsyncSessionFactory() as db:
            current = await db.get(Credential, credential.id)
            current.metadata_json = {"quotaRevision": uuid4().hex}
            replacement = quota.QuotaConnection.from_credential(connection.provider_id, current)
            await db.commit()
        await quota.record_quota(connection, update.model_copy(update={"observed_at": datetime.now(UTC)}))
        async with AsyncSessionFactory() as db:
            assert await quota.read_quota(db, replacement) is None
    finally:
        async with AsyncSessionFactory() as db:
            await db.delete(await db.get(UserAccount, user.id))
            await db.commit()
        await engine.dispose()

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.routes import providers as routes
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import Credential, UserAccount
from mato_loop_backend.providers.codex import quota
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
async def test_codex_quota_auth_and_owner_scope(
    monkeypatch, admin, shared, mismatched_credential, enabled, allowed
):
    user = UserAccount(id=uuid4(), is_admin=admin)
    owner_id = None if shared else user.id
    credential = Credential(
        id=uuid4(),
        user_id=uuid4() if mismatched_credential else owner_id,
        kind="codex-oauth",
        encrypted_payload=b"revision",
    )
    provider = LlmProviderConfig(
        name="Codex", adapter_type="openai-codex", owner_id=owner_id,
        credential_id=credential.id, enabled=enabled,
    )
    monkeypatch.setattr(
        routes, "load_effective_ai", AsyncMock(return_value=AiSettings(providers=[provider]))
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    refresh = AsyncMock(side_effect=quota.ProviderError("No quota credentials"))
    monkeypatch.setattr(quota, "refresh_codex_credential", refresh)

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db_session] = lambda: db
    path = f"/providers/{provider.id}/codex/quota"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 401
        app.dependency_overrides[require_user] = lambda: user
        response = await client.get(path)

    assert (response.status_code, response.json()) == (200, None)
    if allowed:
        refresh.assert_awaited_once_with(db, credential, owner_id=owner_id)
    else:
        refresh.assert_not_awaited()


async def test_codex_quota_reads_only_reported_windows_and_reloads_after_reconnect(monkeypatch):
    credential = Credential(
        id=uuid4(), user_id=uuid4(), kind="codex-oauth", encrypted_payload=b"original",
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    monkeypatch.setattr(quota, "refresh_codex_credential", AsyncMock(return_value={"access": "example"}))
    requests = []

    async def upstream(request):
        requests.append((request.method, str(request.url)))
        return httpx.Response(200, json={
            "account_id": "not-exposed",
            "rate_limit": {"primary_window": {"used_percent": 25 * len(requests), "reset_at": 1800000000}},
        })

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(upstream), **kwargs)
    )

    async def load():
        return await quota.load_codex_quota(db, credential.id, owner_id=credential.user_id, provider_id=credential.id)

    first, duplicate = await asyncio.gather(load(), load())
    assert first == duplicate == await load()
    assert first is not None
    payload = first.model_dump(mode="json", by_alias=True)
    assert datetime.fromisoformat(payload.pop("observedAt")).tzinfo is not None
    assert payload == {"windows": [{"remainingPercent": 75, "windowSeconds": None, "resetAt": 1800000000}]}

    credential.encrypted_payload = b"replacement"
    replacement = await load()
    assert replacement is not None and replacement.windows[0].remaining_percent == 50
    assert requests == [("GET", "https://chatgpt.com/backend-api/wham/usage")] * 2


async def test_live_quota_updates_rest_snapshot_and_notifies_only_on_change(monkeypatch):
    from contextlib import aclosing

    from mato_loop_backend.change_events import ChangeEventBroker

    broker = ChangeEventBroker()
    monkeypatch.setattr(quota, "change_events", broker)
    credential = Credential(id=uuid4(), user_id=uuid4(), kind="codex-oauth", encrypted_payload=b"live")
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    key = quota.quota_key(credential)
    async with aclosing(broker.subscribe(credential.user_id)) as stream:
        await anext(stream)
        snapshot = quota.quota_from_event({"rate_limits": {"primary": {"used_percent": 100, "window_minutes": 300}}})
        quota.cache_quota(key, credential.id, snapshot)
        delivery = await asyncio.wait_for(anext(stream), 1)
        quota.cache_quota(key, credential.id, snapshot)
        async with aclosing(broker.subscribe(credential.user_id, delivery.cursor)) as resumed:
            loaded = await quota.load_codex_quota(db, credential.id, owner_id=credential.user_id, provider_id=credential.id)
            assert (delivery.changes, (await anext(resumed)).changes, loaded.windows[0].remaining_percent) == (
                {("codex_quota", credential.id)}, set(), 0,
            )


async def test_quota_refresh_runs_after_warm_cache_without_another_turn(monkeypatch):
    credential = Credential(id=uuid4(), user_id=uuid4(), kind="codex-oauth", encrypted_payload=b"warm")
    key = quota.quota_key(credential)
    monkeypatch.setattr(quota, "_SUCCESS_TTL", 0.02)
    refreshed = asyncio.Event()

    async def fetch(*_args):
        quota._in_flight.pop(key, None)
        refreshed.set()

    lookup = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(quota, "_fetch_quota", lookup)
    snapshot = quota.quota_from_event({"rate_limits": {"primary": {"used_percent": 25}}})
    quota.cache_quota(key, credential.id, snapshot)
    quota.schedule_quota_refresh(key, credential.id)
    quota.cache_quota(key, credential.id, snapshot)
    quota.schedule_quota_refresh(key, credential.id)
    quota.schedule_quota_refresh(key, credential.id)
    lookup.assert_not_awaited()
    await asyncio.wait_for(refreshed.wait(), 1)
    lookup.assert_awaited_once_with(key, credential.id, None)

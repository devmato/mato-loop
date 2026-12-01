from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mato_loop_backend.api.routes.token_usage import _usage, router
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import TokenUsage, UserAccount
from mato_loop_backend.providers import service
from mato_loop_backend.providers import usage as usage_service
from mato_loop_backend.providers.base import ProviderError, ProviderResult
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.security import require_user
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


@pytest.mark.parametrize("accounting_fails", [False, True])
async def test_usage_tracks_each_retry(monkeypatch, accounting_fails):
    provider = LlmProviderConfig(
        name="Provider", adapter_type="openai-compatible",
        pseudonymization_enabled=False, config={"base_url": "http://provider.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="model")
    attempts = [uuid4(), uuid4()]
    failure = RuntimeError("Usage storage unavailable")
    start = AsyncMock(side_effect=[attempts[0], failure, attempts[1]] if accounting_fails else attempts)
    finish = AsyncMock(side_effect=failure if accounting_fails else None)
    monkeypatch.setattr(service, "start_attempt", start)
    monkeypatch.setattr(service, "finish_attempt", finish)
    monkeypatch.setattr(service.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(service, "chat_completions", AsyncMock(side_effect=[
        *[ProviderError("failed", status_code=500) for _ in range(2 if accounting_fails else 1)],
        ProviderResult(content="ok", usage={"input_tokens": 10, "output_tokens": 2}),
    ]))
    context = UsageContext(uuid4(), "chat")

    result = await service.ProviderService.complete(
        AsyncMock(), provider=provider, model=model, messages=[], tools=[],
        usage_context=context, safety_reserve_tokens=100,
    )

    if accounting_fails:
        assert result.content == "ok"
    else:
        assert finish.await_args_list == [
            ((attempts[0], {}), {"status": "failed"}),
            ((attempts[1], {"input_tokens": 10, "output_tokens": 2}), {"status": "completed"}),
        ]


async def test_usage_routes_enforce_ownership_and_admin():
    user_id = uuid4()
    db = AsyncMock()
    db.execute.return_value = Mock(all=Mock(return_value=[]))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: SimpleNamespace(id=user_id, is_admin=False)
    app.dependency_overrides[get_db_session] = lambda: db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/token-usage/users")).status_code == 403
        assert (await client.get("/token-usage/me?period=all")).status_code == 200
    statement = db.execute.await_args.args[0]
    assert user_id in statement.compile().params.values()


async def test_usage_aggregates_only_owner_and_reports_missing(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            owner = UserAccount(id=uuid4(), username=f"usage-{uuid4().hex}")
            other = UserAccount(id=uuid4(), username=f"usage-{uuid4().hex}")
            db.add_all([owner, other])
            await db.flush()
            provider_id = uuid4()
            for user, input_tokens, output_tokens in ((owner, 12, 3), (owner, None, 2), (other, 100, 50)):
                db.add(TokenUsage(
                    user_id=user.id, provider_id=provider_id, provider_name="test",
                    model_id="test", purpose="chat", status="completed",
                    input_tokens=input_tokens, output_tokens=output_tokens,
                ))
            await db.flush()
            rows = await _usage(db, owner.id, None)
            assert [(r.user_id, r.input_tokens, r.output_tokens, r.missing) for r in rows] == [
                (owner.id, 12, 5, 1),
            ]
            await db.rollback()
    finally:
        await engine.dispose()


async def test_usage_attempt_survives_separate_transactions(request, monkeypatch):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(usage_service, "AsyncSessionFactory", factory)
    user_id = uuid4()
    provider = LlmProviderConfig(name="test", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    try:
        async with factory() as db:
            db.add(UserAccount(id=user_id, username=f"usage-{uuid4().hex}"))
            await db.commit()
        attempt = await usage_service.start_attempt(UsageContext(user_id, "chat"), provider, model)
        await usage_service.finish_attempt(attempt, {"input_tokens": 9, "output_tokens": 2})
        async with factory() as db:
            rows = await _usage(db, user_id, None)
            assert [(r.input_tokens, r.output_tokens, r.missing) for r in rows] == [(9, 2, 0)]
    finally:
        async with factory() as db:
            user = await db.get(UserAccount, user_id)
            if user is not None:
                await db.delete(user)
                await db.commit()
        await engine.dispose()

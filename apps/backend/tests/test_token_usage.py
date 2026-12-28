from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import ContextProjection
from mato_loop_backend.api.routes.token_usage import _usage, _usage_window, router
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import ChatSession, Message, TokenUsage, UserAccount
from mato_loop_backend.providers import service
from mato_loop_backend.providers import usage as usage_service
from mato_loop_backend.providers.base import ProviderError, ProviderResult, ReportedUsage
from mato_loop_backend.providers.usage import UsageContext, session_chat_usage
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import session_model_context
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
    inputs = dict(provider=provider, model=model, messages=[], tools=[])
    prepared = await service.ProviderService.prepare_request(**inputs, chat=True)

    db = AsyncMock()
    projection = ContextProjection(
        inputs["messages"], prepared.input_tokens, 0, reserved_output_tokens=prepared.reserved_output_tokens,
    )
    sealed = await ContextManager.seal_chat(db, projection, prepared, context, records=[], safety_reserve_tokens=100)
    result = await service.ProviderService.complete_chat(
        db, prepared_request=sealed, before_transport=sealed.commit_context, usage_context=context,
    )
    db.commit.assert_awaited_once()

    if accounting_fails:
        assert result.content == "ok"
    else:
        assert finish.await_args_list == [
            ((attempts[0], {}), {"status": "failed", "reported_usage": None}),
            ((attempts[1], {"input_tokens": 10, "output_tokens": 2}), {"status": "completed", "reported_usage": None}),
        ]


async def test_account_usage_requires_separate_period_bound_approval():
    from mato_loop_backend.permissions.policy import PermissionDecision
    from mato_loop_backend.permissions.resolution import tool_execution_policy
    from mato_loop_backend.settings import ToolExecutionPolicy, ToolSettings
    from mato_loop_backend.tools.permissions import builtin_permissions
    from mato_loop_backend.tools.usage import GET_USAGE

    context = SimpleNamespace(session=ChatSession(id=uuid4(), user_id=uuid4()), ask=AsyncMock(return_value=PermissionDecision.DENY))
    args = GET_USAGE.validate_arguments({"scope": "account"})
    request, = await builtin_permissions(args, context, GET_USAGE.name)
    assert request.capability == "usage.read" and tool_execution_policy(ToolSettings(), request.capability) == ToolExecutionPolicy.ASK
    assert request.resource_scope == f"{context.session.user_id}:30"
    assert (await GET_USAGE.handler(args, context)).is_error
    context.ask.assert_awaited_once_with(request)
    for invalid in ({"period": "7"}, {"scope": "account", "user_id": str(uuid4())}):
        with pytest.raises(ValidationError):
            GET_USAGE.validate_arguments(invalid)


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
        assert (await client.get("/token-usage/me?period=today&timezone=Europe/Berlin")).status_code == 200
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
            rows = await _usage(db, owner.id, _usage_window("all"))
            assert [(r.user_id, r.input_tokens, r.output_tokens, r.missing) for r in rows] == [
                (owner.id, 12, 5, 1),
            ]
            second = uuid4()
            db.add(TokenUsage(user_id=owner.id, provider_id=second, provider_name="test", model_id="test",
                              purpose="chat", status="completed", input_tokens=8, output_tokens=1, total_tokens=9))
            await db.flush()
            report = await usage_service.account_token_usage(db, owner.id, None)
            assert {row["providerId"]: row["inputTokens"] for row in report["breakdown"]} == {
                str(provider_id): 12, str(second): 8,
            }
            assert report["account"]["missing"] == 1 and "totalTokens" not in report["account"]
            await db.rollback()
    finally:
        await engine.dispose()


async def test_session_chat_usage_weights_only_reported_cache_data(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine)
    try:
        async with factory() as db:
            owner, other = (UserAccount(id=uuid4(), username=f"usage-{uuid4().hex}") for _ in range(2))
            db.add_all([owner, other])
            await db.flush()
            provider_id, session_id, empty_session_id = uuid4(), uuid4(), uuid4()
            defaults = dict(user_id=owner.id, session_id=session_id, provider_id=provider_id,
                            provider_name="test", model_id="test", purpose="chat", status="completed",
                            input_tokens=10_000, output_tokens=5, cached_input_tokens=9_998)
            db.add_all(TokenUsage(**(defaults | row)) for row in [
                {},
                dict(input_tokens=20, cached_input_tokens=0, cache_write_input_tokens=20),
                dict(input_tokens=400, output_tokens=None, cached_input_tokens=None),
                dict(user_id=other.id), dict(session_id=uuid4()),
                dict(purpose="title"), dict(status="interrupted"),
                dict(provider_id=uuid4()), dict(model_id="other"),
            ])
            await db.flush()
            model = ModelConfig(provider_id=provider_id, model_id="test")
            usage = await session_chat_usage(db, session_id, owner.id, model=model)
            assert usage.model_dump() == {
                "inputTokens": 10_420, "outputTokens": 10, "cachedInputTokens": 9_998,
                "uncachedInputTokens": None, "cacheWriteInputTokens": 20, "cacheHitPercentage": 99,
                "modelCalls": 3, "callsWithUsage": 2, "callsWithCache": 2,
                "providerUsage": None,
            }
            db.add(TokenUsage(**(defaults | dict(session_id=empty_session_id, cached_input_tokens=10_000))))
            await db.flush()
            full_hit = await session_chat_usage(db, empty_session_id, owner.id)
            assert (full_hit.cacheHitPercentage, full_hit.uncachedInputTokens) == (100, 0)
            assert await session_chat_usage(db, uuid4(), owner.id) == usage_service.SessionChatUsage()
    finally:
        await engine.dispose()


async def test_anthropic_costs_share_rates_for_session_and_provider(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine)
    try:
        async with factory() as db:
            owner, other = (UserAccount(id=uuid4(), username=f"cost-{uuid4().hex}") for _ in range(2))
            db.add_all([owner, other])
            await db.flush()
            provider_id, session_id = uuid4(), uuid4()
            defaults = dict(user_id=owner.id, session_id=session_id, provider_id=provider_id,
                            provider_name="test", model_id="claude-sonnet-5-5", purpose="chat", status="completed",
                            input_tokens=100_000, output_tokens=10_000,
                            cached_input_tokens=20_000, cache_write_input_tokens=30_000)
            db.add_all(TokenUsage(**(defaults | row)) for row in [
                {},  # 0.1 input + 0.1 output + 0.002 reads + 0.075 writes
                dict(model_id="claude-haiku-5-5", input_tokens=100_001,
                     cached_input_tokens=0, cache_write_input_tokens=0),  # 0.0750005
                dict(model_id="unknown"), dict(output_tokens=None), dict(status="interrupted"),
                dict(session_id=uuid4()), dict(user_id=other.id), dict(provider_id=uuid4()),
            ])
            await db.flush()
            model = ModelConfig(provider_id=provider_id, model_id="claude-sonnet-5-5")
            metric = usage_service.provider_usage_metric(LlmProviderConfig(name="Claude", adapter_type="anthropic"))
            session = await session_chat_usage(db, session_id, owner.id, model=model, metric=metric)
            rows = await _usage(db, owner.id, _usage_window("30"), provider_id=provider_id, metric=metric)
            assert (session.providerUsage, sum(r.provider_usage.amount for r in rows if r.provider_usage.amount is not None),
                    sum(r.provider_usage.missingAttempts for r in rows)) == (
                usage_service.UsageTotal(amount=Decimal("0.3520005"), unit="USD", source="estimated", missingAttempts=3),
                Decimal("0.6290005"), 3,
            )
    finally:
        await engine.dispose()


async def test_openai_costs_use_per_request_cache_and_context_rates_on_local_day(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    try:
        async with async_sessionmaker(engine)() as db:
            owner = UserAccount(id=uuid4(), username=f"cost-{uuid4().hex}")
            db.add(owner)
            await db.flush()
            provider = LlmProviderConfig(name="API", adapter_type="openai-compatible",
                                         config={"base_url": "https://api.openai.com/v1", "api_type": "responses"})
            metric = usage_service.provider_usage_metric(provider)
            start = datetime(2026, 10, 24, 22, tzinfo=UTC)
            end = start + timedelta(hours=25)
            defaults = dict(user_id=owner.id, provider_id=provider.id, provider_name="API", model_id="gpt-6.2-sol",
                            purpose="chat", status="completed", input_tokens=272_000, output_tokens=10_000,
                            cached_input_tokens=20_000, cache_write_input_tokens=30_000, created_at=start)
            db.add_all(TokenUsage(**(defaults | row)) for row in [
                {}, dict(input_tokens=272_001, created_at=end - timedelta(seconds=1)),
                dict(created_at=start - timedelta(seconds=1)), dict(created_at=end),
                dict(model_id="unknown"), dict(output_tokens=None), dict(input_tokens=1),
            ])
            await db.flush()
            window = _usage_window("day", date(2026, 10, 25), "Europe/Berlin")
            rows = await _usage(db, owner.id, window, provider_id=provider.id, metric=metric)
            assert [r.provider_usage for r in rows] == [
                usage_service.UsageTotal(amount=Decimal("1.813004"), unit="USD", source="estimated", missingAttempts=2),
                usage_service.UsageTotal(amount=None, unit="USD", source="estimated", missingAttempts=1),
            ]
    finally:
        await engine.dispose()


async def test_deepseek_session_prices_cache_and_peak_hours_per_request(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    try:
        async with async_sessionmaker(engine)() as db:
            owner = UserAccount(id=uuid4(), username=f"cost-{uuid4().hex}")
            db.add(owner)
            await db.flush()
            provider = LlmProviderConfig(name="API", adapter_type="openai-compatible",
                                         config={"base_url": "https://api.deepseek.com/v1/"})
            model = ModelConfig(provider_id=provider.id, model_id="deepseek-flash")
            session_id = uuid4()
            monday = datetime(2026, 12, 28, tzinfo=UTC)
            defaults = dict(user_id=owner.id, session_id=session_id, provider_id=provider.id, provider_name="API",
                            purpose="chat", status="completed", input_tokens=100_000, output_tokens=10_000,
                            cached_input_tokens=20_000, model_id=model.model_id)
            db.add_all(TokenUsage(**(defaults | row)) for row in [
                dict(created_at=monday.replace(hour=1)),
                dict(created_at=monday.replace(hour=4), model_id="deepseek-v4-flash"),
                dict(created_at=monday.replace(hour=6), model_id="deepseek-v4-pro"),
                dict(created_at=monday.replace(hour=10), model_id="deepseek-v4-pro"),
                dict(created_at=datetime(2026, 12, 27, 2, tzinfo=UTC)),  # Sunday
                dict(created_at=datetime(2027, 1, 1, 7, tzinfo=UTC)),  # Friday, public holiday
                dict(model_id="unknown"), dict(cached_input_tokens=None), dict(input_tokens=1),
            ])
            await db.flush()
            session = await session_chat_usage(db, session_id, owner.id, model=model,
                                               metric=usage_service.provider_usage_metric(provider))
            # Five off-peak Flash equivalents at $0.01806 and three Pro at $0.07304.
            assert session.providerUsage == usage_service.UsageTotal(
                amount=Decimal("0.30942"), unit="USD", source="estimated", missingAttempts=3,
            )
    finally:
        await engine.dispose()


@pytest.mark.parametrize("base_url", ["https://example.org/v1", "https://api.deepseek.com.example.org/v1"])
def test_compatible_endpoints_do_not_inherit_official_rates(base_url):
    provider = LlmProviderConfig(name="OpenAI API", adapter_type="openai-compatible", config={"base_url": base_url})
    assert usage_service.provider_usage_metric(provider) is None


async def test_session_model_context_skips_newer_messages_without_matching_context(request):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine)
    try:
        async with factory() as db:
            user = UserAccount(id=uuid4(), username=f"context-{uuid4().hex}")
            db.add(user)
            await db.flush()
            session = ChatSession(user_id=user.id)
            db.add(session)
            await db.flush()
            model = ModelConfig(provider_id=uuid4(), model_id="test")
            performance = {"providerId": str(model.provider_id), "modelId": model.model_id, "inputBudgetTokens": 100}
            for fields in (
                {"estimatedInputTokens": 41},
                {"estimatedInputTokens": 60, "providerId": str(uuid4())},
                {"activeDurationMs": 1000},
            ):
                db.add(Message(session_id=session.id, role="assistant", provider_data={
                    "_matoloop": {"performance": performance | fields},
                    "usage": {"input_tokens": 40, "cached_input_tokens": 30 if fields.get("estimatedInputTokens") == 41 else 0},
                }))
                await db.flush()
            assert await session_model_context(db, session.id, model) == {
                "estimatedInputTokens": 41, "inputBudgetTokens": 100, "cacheHitPercentage": 75,
            }
    finally:
        await engine.dispose()


async def test_usage_attempt_survives_separate_transactions(request, monkeypatch):
    if not request.config.getoption("--subagent-db"):
        pytest.skip("requires the development PostgreSQL database")
    engine = create_async_engine(get_runtime_config().database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(usage_service, "AsyncSessionFactory", factory)
    user_id = uuid4()
    provider = LlmProviderConfig(name="test", adapter_type="github-copilot")
    model = ModelConfig(provider_id=provider.id, model_id="test")
    try:
        async with factory() as db:
            db.add(UserAccount(id=user_id, username=f"usage-{uuid4().hex}"))
            await db.commit()
        attempt = await usage_service.start_attempt(UsageContext(user_id, "chat"), provider, model)
        await usage_service.finish_attempt(attempt, {"input_tokens": 9, "output_tokens": 2},
                                           reported_usage=ReportedUsage(125_000_001, "github_ai_credit"))
        missing = await usage_service.start_attempt(UsageContext(user_id, "chat"), provider, model)
        await usage_service.finish_attempt(missing, {"input_tokens": 1, "output_tokens": 1})
        async with factory() as db:
            row, = await _usage(db, user_id, _usage_window("all"), provider_id=provider.id,
                                metric=usage_service.provider_usage_metric(provider))
            assert (row.input_tokens, row.output_tokens, row.provider_usage) == (
                10, 3, usage_service.UsageTotal(amount=Decimal("0.125000001"), unit="github_ai_credit",
                                               source="reported", missingAttempts=1),
            )
    finally:
        async with factory() as db:
            user = await db.get(UserAccount, user_id)
            if user is not None:
                await db.delete(user)
                await db.commit()
        await engine.dispose()

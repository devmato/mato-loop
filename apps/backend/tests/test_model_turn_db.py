import asyncio
import time
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.model_turn import complete_model_turn
from mato_loop_backend.agent.projection import ContextProjection
from mato_loop_backend.agent.run_contracts import _VisibleResponse
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.models import AgentRun, ChatSession
from mato_loop_backend.providers import service
from mato_loop_backend.providers.base import ProviderResult
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings.models import (
    AgentRuntimeSettings,
    LlmProviderConfig,
    ModelConfig,
)


async def test_waiting_model_turns_release_postgres_connections(request, monkeypatch):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires migrated development PostgreSQL")
    engine = create_async_engine(get_runtime_config().database_url, pool_size=4, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    entered, finish = asyncio.Barrier(5), asyncio.Event()
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="model")

    async def wait_on_model(**_kwargs):
        await entered.wait()
        await finish.wait()
        return ProviderResult(content="Done")

    monkeypatch.setattr(service, "chat_completions", wait_on_model)

    async def turn():
        session = ChatSession(id=uuid4(), user_id=uuid4(), title="Pool regression")
        messages = [{"role": "user", "content": "Hi"}]
        async with sessions() as db:
            run = AgentRun(id=uuid4(), session_id=session.id)
            prepared = await service.ProviderService.prepare_request(
                provider=provider, model=model, messages=messages, tools=[], chat=True, run_id=run.id,
            )
            projection = ContextProjection(
                messages, prepared.input_tokens, 4096, reserved_output_tokens=prepared.reserved_output_tokens,
            )
            await ContextManager.seal_chat(
                db, projection, prepared, UsageContext(session.user_id, "chat", session.id, run.id),
                records=[], safety_reserve_tokens=AgentRuntimeSettings().safety_reserve_tokens,
            )
            await complete_model_turn(
                AgentRuntime, db, run, session, _VisibleResponse(), projection=projection,
                model_request=1, user_message=None, hold_response=False,
            )

    try:
        async with asyncio.timeout(10), asyncio.TaskGroup() as group:
            for _ in range(4):
                group.create_task(turn())
            await entered.wait()
            checked_out = engine.pool.checkedout()
            started = time.monotonic()
            try:
                async with asyncio.timeout(0.5), sessions() as db:
                    await db.execute(text("SELECT 1"))
                probe = f"{(time.monotonic() - started) * 1000:.1f} ms"
            except TimeoutError:
                probe = "timed out after 500 ms"
            print(f"Waiting model streams: {checked_out} connections checked out; independent query: {probe}")
            finish.set()
        assert checked_out == 0
    finally:
        await engine.dispose()

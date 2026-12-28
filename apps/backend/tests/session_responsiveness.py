"""Opt-in PostgreSQL load check: run with --subagent-db -s, without xdist."""

import asyncio
import json
import math
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_native_subagent_integration import native_database as native_database

from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.app import startup_heap
from mato_loop_backend.diagnostics.timing import TimedQueuePool, full_collection_times
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ChatSession, Message
from mato_loop_backend.providers import service, usage
from mato_loop_backend.providers.base import ProviderResult, ToolCall
from mato_loop_backend.settings import AiSettings, SettingsStore
from mato_loop_backend.settings.models import BUILD_PROFILE_ID


@pytest.fixture(scope='module', autouse=True)
def worker():
    with startup_heap():
        yield


def history(session_id, batches):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(batches):
        call = {'id': f'call_{i}', 'name': 'shell_run', 'arguments': {'command': 'printf synthetic'}}
        evidence = '\n'.join(f'Row {i}.{n}: rack {n % 9}, units {i+n}, checked.' for n in range(230))
        for j, (role, data) in enumerate([
            ('user', {'content': 'Check inventory.'}), ('assistant', {'tool_calls': [call]}),
            ('tool', {'tool_call_id': call['id'], 'content': json.dumps({'exitCode': 0, 'output': {'stdout': evidence}}),
                      'provider_data': {'_matoloop': {'toolName': 'shell_run', 'contextPreviewCharacters': None}}}),
            ('assistant', {'content': 'Checked.'}),
        ]):
            yield Message(session_id=session_id, role=role, trust_level='public',
                          created_at=start + timedelta(seconds=i * 4 + j), **{'content': '', **data})


def percentile(samples, fraction):
    return round(sorted(samples)[math.ceil(len(samples) * fraction) - 1] * 1000, 1)


@pytest.mark.parametrize('native_database', [TimedQueuePool], indirect=True)
async def test_session_first_view_under_load(native_database, monkeypatch):
    fixture = native_database
    chats = [uuid4() for _ in range(4)]
    rounds = 16

    async def respond(*, request, **kwargs):
        body = await asyncio.to_thread(service._responses_body, request)
        if request.observe_body:
            await request.observe_body(body)
        calls = sum(call['name'] == 'search_tools' for row in request.messages for call in row.get('tool_calls') or [])
        if calls < rounds - 1:
            return ProviderResult(tool_calls=[ToolCall(f'find_{calls}', 'search_tools', {'query': f'read {calls}'})],
                                  finish_reason='tool_calls')
        return ProviderResult(content='Done.', finish_reason='stop')

    monkeypatch.setattr(usage, 'AsyncSessionFactory', fixture.factory)
    monkeypatch.setattr(service, 'responses_api', respond)
    async with fixture.factory.begin() as db:
        ai = await SettingsStore.load(db, AiSettings)
        ai.providers[0].config = {'api_type': 'responses', 'base_url': 'https://offline.invalid/v1'}
        ai.models[0].context_window_tokens = 600_000
        await SettingsStore.save(db, ai)
        for sid, batches in zip(chats, (40, 80, 120, 160), strict=True):
            db.add(ChatSession(id=sid, user_id=fixture.user.id, title='Synthetic inventory',
                               preferred_execution_agent_id=fixture.agent.id, current_directory='/workspace',
                               title_generation_status='skipped', agent_profile_id=BUILD_PROFILE_ID,
                               model_config_id=fixture.model.id, memory_mode='disabled'))
            await db.flush()
            SessionStorage().provision(sid, user_id=fixture.user.id)
            db.add_all(history(sid, batches))

    async def run(sid):
        rid = uuid4()
        fixture.owned_runs.add(rid)
        async with fixture.factory() as db:
            await AgentRuntime.start(db, await db.get(ChatSession, sid), 'Continue.', run_id=rid)
        await AgentRuntime._tasks[rid]
        async with fixture.factory() as db:
            result = await db.get(AgentRun, rid)
            assert result.status == 'completed', result.error

    async def first_view(index):
        sid = chats[index % len(chats)]
        started = perf_counter()
        response = await fixture.client.get(f'/api/sessions/{sid}', params={'historyPreview': True, 'firstView': True})
        assert response.raise_for_status().json()['id'] == str(sid)
        return perf_counter() - started

    idle = [await first_view(i) for i in range(12)]
    lag, loaded = [], []

    async def heartbeat():
        while not finished.is_set():
            start = perf_counter()
            await asyncio.sleep(.01)
            lag.append(perf_counter() - start - .01)

    finished = asyncio.Event()
    with full_collection_times() as collections:
        async with asyncio.timeout(120), asyncio.TaskGroup() as group:
            group.create_task(heartbeat())
            tasks = [group.create_task(run(sid)) for sid in chats]
            while not all(task.done() for task in tasks):
                loaded.append(await first_view(len(loaded)))
                await asyncio.sleep(.025)
            finished.set()

    for name, samples in [('idle', idle), ('loaded', loaded), ('lag', lag)]:
        print(name, len(samples), 'p50/p95/p99/max ms', [percentile(samples, p) for p in (.5, .95, .99, 1)])
    async with fixture.factory() as db:
        metrics = Message.provider_data['_matoloop']['performance']
        data = (await db.scalars(select(metrics).where(Message.session_id.in_(chats), metrics.is_not(None)))).all()
        sizes = [m['estimatedInputTokens'] for m in data if m]
    print('estimated input tokens', len(sizes), min(sizes), max(sizes))
    print('full collections', len(collections), 'max ms', round(max(collections, default=0) * 1000, 1))
    assert len(sizes) == len(chats) * rounds and min(sizes) >= 100_000 and max(sizes) >= 400_000
    assert percentile(lag, .99) < 100 and percentile(loaded, .95) < 300

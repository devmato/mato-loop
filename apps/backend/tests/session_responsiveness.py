"""Opt-in PostgreSQL load check: run with --subagent-db -s, without xdist.

Select one SESSION_LOAD in the test container: 1/4 (default), 3/6, 5/20, 10/40
(users/concurrent runs), or neighbor (four runs, separate read-only owner).
SESSION_IMAGES sets PNGs per active history (0..64); SESSION_ROUNDS is 2..16 (default 16).
"""

import asyncio
import json
import math
import os
import resource
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import uuid4

import httpx
import pytest
from document_helpers import png
from sqlalchemy import select
from test_native_subagent_integration import native_database as native_database

from mato_loop_backend.agent.cpu import cpu_pool
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.app import startup_heap
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.diagnostics.timing import full_collection_times
from mato_loop_backend.execution import execution_agent_connections
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.media.attachments import MAX_ATTACHMENTS_PER_MESSAGE, AttachmentService
from mato_loop_backend.models import AgentRun, ChatSession, ExecutionAgent, Message, UserAccount
from mato_loop_backend.providers import service, usage
from mato_loop_backend.providers.base import ProviderResult, ToolCall, chat_media_limit
from mato_loop_backend.security import create_login_session
from mato_loop_backend.settings import AiSettings, SettingsStore
from mato_loop_backend.settings.models import BUILD_PROFILE_ID, ModelInputModality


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


async def seed_chat(db, agent, model_id, batches, images):
    sid = uuid4()
    db.add(ChatSession(id=sid, user_id=agent.user_id, title='Synthetic inventory',
                       preferred_execution_agent_id=agent.id, current_directory='/workspace',
                       title_generation_status='skipped', agent_profile_id=BUILD_PROFILE_ID,
                       model_config_id=model_id, memory_mode='disabled'))
    await db.flush()
    SessionStorage().provision(sid, user_id=agent.user_id)
    # Flush one history at a time; don't retain the ORM graph across owners.
    messages = list(history(sid, batches))
    db.add_all(messages)
    await db.flush()
    if images:
        uploads = [m for m in reversed(messages) if m.role == 'user']
        attachments = AttachmentService()
        for i, data in enumerate(images):
            turn, position = divmod(i, MAX_ATTACHMENTS_PER_MESSAGE)
            await attachments.create_image(db, uploads[turn], data, 'image/png',
                                           filename=f'rack-{i}.png', position=position)
    return sid


def percentile(samples, fraction):
    return round(sorted(samples)[math.ceil(len(samples) * fraction) - 1] * 1000, 1)


@pytest.mark.parametrize('native_database', ['pooled'], indirect=True)
async def test_session_first_view_under_load(native_database, monkeypatch):
    fixture = native_database
    scenario = os.getenv('SESSION_LOAD', '1/4')
    owners = {'1/4': 1, '3/6': 3, '5/20': 5, '10/40': 10, 'neighbor': 2}[scenario]
    histories = (40, 160) if scenario == '3/6' else (40, 80, 120, 160)
    image_count = int(os.getenv('SESSION_IMAGES', '0'))
    rounds = int(os.getenv('SESSION_ROUNDS', '16'))
    assert 2 <= rounds <= 16
    chats, reader_chats, readers = [], [], []

    async def respond(*, request, **kwargs):
        assert sum(part.modality == 'image' and part.status == 'ready' for part in request.media) == image_count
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
        assert 0 <= image_count <= chat_media_limit(ai.models[0])
        images = [png((i, 64, 128)) for i in range(image_count)]
        if images:
            ai.models[0].input_modalities.add(ModelInputModality.IMAGE)
        await SettingsStore.save(db, ai)
        agents = [fixture.agent]
        for i in range(1, owners):
            user = UserAccount(username=f'load-{i}')
            db.add(user)
            await db.flush()
            agent = ExecutionAgent(user_id=user.id, alias='Test computer', home_directory='/workspace')
            db.add(agent)
            await db.flush()
            agents.append(agent)
        operations = execution_agent_connections.snapshot(fixture.agent.id)
        snapshots = {agent.id: operations for agent in agents}
        monkeypatch.setattr(execution_agent_connections, 'snapshot', snapshots.get)
        for agent in agents:
            reader_only = agent is fixture.agent and scenario == 'neighbor'
            owned = []
            for batches in histories:
                sid = await seed_chat(db, agent, fixture.model.id, batches, [] if reader_only else images)
                owned.append(sid)
                if agent is fixture.agent:
                    reader_chats.append(sid)
                if not reader_only:
                    chats.append(sid)
            if os.getenv('SESSION_READERS') == 'all' and scenario != 'neighbor':
                token, _ = await create_login_session(db, await db.get(UserAccount, agent.user_id))
                readers.append((token, owned))

    async def run(sid):
        rid = uuid4()
        fixture.owned_runs.add(rid)
        async with fixture.factory() as db:
            await AgentRuntime.start(db, await db.get(ChatSession, sid), 'Continue.', run_id=rid)
        await AgentRuntime._tasks[rid]
        async with fixture.factory() as db:
            result = await db.get(AgentRun, rid)
            assert result.status == 'completed', result.error

    timings = []

    async def first_view(index, client=fixture.client, sessions=reader_chats):
        sid = sessions[index % len(sessions)]
        started = perf_counter()
        response = await client.get(f'/api/sessions/{sid}', params={'historyPreview': True, 'firstView': True})
        assert response.raise_for_status().json()['id'] == str(sid)
        timings.append([float(part.split(';')[1].removeprefix('dur='))
                        for part in response.headers['server-timing'].split(', ')])
        return perf_counter() - started

    idle = [await first_view(i) for i in range(12)]
    timings.clear()
    lag, loaded = [], []

    async def heartbeat():
        while not finished.is_set():
            start = perf_counter()
            await asyncio.sleep(.01)
            lag.append(perf_counter() - start - .01)

    finished = asyncio.Event()

    async def navigate(token, sessions):
        samples = []
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fixture.app), base_url='http://test') as client:
            client.cookies.set(get_runtime_config().session_cookie_name, token)
            while not finished.is_set():
                samples.append(await first_view(len(samples), client, sessions))
                try:
                    await asyncio.wait_for(finished.wait(), .8)
                except TimeoutError:
                    pass
        return samples

    print('load', scenario, 'runs', len(chats), 'rounds/run', rounds, 'images/run', image_count)
    started = perf_counter()
    with full_collection_times() as collections:
        async with cpu_pool(), asyncio.timeout(30 * len(chats)), asyncio.TaskGroup() as group:
            group.create_task(heartbeat())
            tasks = [group.create_task(run(sid)) for sid in chats]
            navigators = [group.create_task(navigate(*reader)) for reader in readers]
            while not all(task.done() for task in tasks):
                loaded.append(await first_view(len(loaded)))
                await asyncio.sleep(.025)
            finished.set()

    elapsed = perf_counter() - started
    print('slowest ms [app, checkout, sql, serialize]', sorted(timings, reverse=True)[:5])
    print('load s', round(elapsed, 2), 'rounds/s', round(len(chats) * rounds / elapsed, 2),
          'views/s', round(len(loaded) / elapsed, 2),
          'peak worker MiB', resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
    per_owner = [(f'reader-{i}', task.result()) for i, task in enumerate(navigators)]
    for name, samples in [('idle', idle), ('loaded', loaded), ('lag', lag), *per_owner]:
        print(name, len(samples), 'p50/p95/p99/max ms', [percentile(samples, p) for p in (.5, .95, .99, 1)])
    async with fixture.factory() as db:
        metrics = Message.provider_data['_matoloop']['performance']
        data = (await db.scalars(select(metrics).where(Message.session_id.in_(chats), metrics.is_not(None)))).all()
        sizes = [m['estimatedInputTokens'] for m in data if m]
    print('estimated input tokens', len(sizes), min(sizes), max(sizes))
    print('full collections', len(collections), 'max ms', round(max(collections, default=0) * 1000, 1))
    assert len(sizes) == len(chats) * rounds and min(sizes) >= 100_000 and max(sizes) >= 400_000
    assert percentile(lag, .99) < 100 and percentile(loaded, .95) < 300
    assert all(percentile(samples, .95) < 300 for _, samples in per_owner)

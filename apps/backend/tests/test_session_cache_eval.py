import io
import json
from argparse import Namespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from PIL import Image

from mato_loop_backend import session_cache_eval
from mato_loop_backend.models import Message, TokenUsage, UserAccount
from mato_loop_backend.session_cache_eval import (
    SessionCacheEvaluator,
    parser,
)


def test_parser_accepts_codex_with_model_default() -> None:
    args = parser().parse_args(["--adapter", "openai-codex", "--user-id", str(uuid4())])

    assert args.adapter == "openai-codex"
    assert args.model is None
    assert args.reasoning_effort is None


def test_openai_compatible_requires_explicit_model(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.argv", ["session-cache", "--adapter", "github-copilot", "--user-id", str(uuid4())])

    with pytest.raises(SystemExit):
        session_cache_eval.main()

    assert "--model is required" in capsys.readouterr().err


async def test_session_payload_omits_unspecified_reasoning_effort() -> None:
    evaluator = SessionCacheEvaluator(Namespace())
    evaluator.model_id = uuid4()
    session_id = uuid4()
    run_id = uuid4()
    evaluator._json = AsyncMock(
        side_effect=[
            {
                "webSearchPolicy": "available",
                "preferredExecutionAgentId": None,
                "currentDirectory": None,
            },
            {"session": {"id": str(session_id)}, "runId": str(run_id)},
        ]
    )

    assert await evaluator._create_session("Test", "full") == (session_id, run_id)
    payload = evaluator._json.await_args_list[1].kwargs["payload"]

    assert "reasoning_effort" not in payload


@pytest.mark.parametrize("admin", [False, True])
async def test_prepare_uses_general_profile_for_ai_defaults(monkeypatch, admin) -> None:
    user = UserAccount(id=uuid4(), username="developer", is_active=True, is_admin=admin)
    db = AsyncMock()
    db.get.return_value = user
    db.scalar.return_value = 0

    @asynccontextmanager
    async def session_factory():
        yield db

    profile_ai = AsyncMock(side_effect=RuntimeError("stop after profile lookup"))
    monkeypatch.setattr(session_cache_eval, "AsyncSessionFactory", session_factory)
    monkeypatch.setattr(session_cache_eval, "load_effective_ai", profile_ai)
    evaluator = SessionCacheEvaluator(Namespace(user_id=user.id, recover=False))

    try:
        await evaluator.prepare()
    except RuntimeError as exc:
        assert str(exc) == "stop after profile lookup"

    assert profile_ai.await_args.args[1:] == (user.id,)


def test_budget_is_reserved_before_each_send(tmp_path):
    assert session_cache_eval._upstream('api.individual.githubcopilot.com') == 'copilot'
    assert session_cache_eval._upstream('chatgpt.com') == 'codex'
    path = tmp_path / 'ledger'
    session_cache_eval.initialize(path, 0, 1)
    session_cache_eval.reserve(path, 'copilot', 'auxiliary')
    with pytest.raises(RuntimeError, match='budget exhausted'):
        session_cache_eval.reserve(path, 'copilot', 'model')
    with pytest.raises(RuntimeError, match='budget exhausted: compatible'):
        session_cache_eval.reserve(path, 'compatible', 'model')


def test_first_checkpoint_requires_cache_reads_on_the_result_that_was_kept():
    accepted = {"acceptedPrefix": True, "cachedInputTokens": None}
    rows = [{"acceptedSummaries": [accepted], "compactionUsage": [{"cachedInputTokens": 123_000}]}]
    assert not session_cache_eval._accepted_summaries_hit_cache(rows)
    accepted["cachedInputTokens"] = 0
    assert not session_cache_eval._accepted_summaries_hit_cache(rows)
    accepted["cachedInputTokens"] = 123_000
    assert session_cache_eval._accepted_summaries_hit_cache(rows)


@pytest.mark.parametrize('cached,answer,reference,image,compacted', [
    (80, 'CEDARFINCH red blue', True, True, False), (80, 'CEDARFINCH red blue', True, True, True),
    (None, 'CEDARFINCH red blue', True, True, False), (80, 'LOST red blue', False, True, True),
    (80, 'CEDARFINCH blue red', True, False, False),
])
async def test_media_rotation_checks_recall_and_background_cost(monkeypatch, tmp_path, cached, answer, reference, image, compacted):
    ledger = str(tmp_path / 'ledger')
    session_cache_eval.initialize(ledger, 0, 0)
    monkeypatch.setenv('MATO_LOOP_CACHE_EVAL_LEDGER', ledger)
    output = tmp_path / 'report.json'
    args = parser().parse_args(['--user-id', str(uuid4()), '--long-history', '--media-rotation',
                                '--history-turns', '3', '--history-batches', '1', '--output', str(output)])
    evaluator = SessionCacheEvaluator(args)
    monkeypatch.setattr(session_cache_eval, 'SessionCacheEvaluator', lambda _: evaluator)
    monkeypatch.setattr(session_cache_eval, 'engine', AsyncMock())
    evaluator.prepare = AsyncMock()
    evaluator.cleanup = AsyncMock(return_value=[])
    evaluator.media_limit = 8
    runs = [uuid4() for _ in range(3)]
    evaluator._json = AsyncMock(side_effect=[{'preferredExecutionAgentId': None}, {'session': {'id': str(uuid4())}},
                                             {}, {'runId': str(runs[2])}])
    evaluator.client = AsyncMock()
    evaluator.client.post.side_effect = [Mock(json=Mock(return_value={'runId': str(rid)})) for rid in runs[:2]]
    rotation = ({'comparison': 'compaction', 'reason': 'media-rotation'} if compacted else
                {'comparison': 'history', 'mediaEvictedCount': 4})
    comparisons = [{'comparison': 'first-observation'}, rotation, {'comparison': 'append'}]
    evaluator._wait_run = AsyncMock(side_effect=[
        (Mock(trust_level='public', pseudonymization_enabled=False), Message(content=reply, provider_data={
            'usage': {'input_tokens': 110_000, 'cached_input_tokens': 109_900, 'output_tokens': 1},
            '_matoloop': {'performance': {'cacheComparison': comparison, 'inputTokenSource': 'usage-calibrated',
                                         'contextPreparation': {'projectionThreadCpuMs': 12, 'historyLoadThreadCpuMs': 9}}},
        })) for comparison, reply in zip(comparisons, ['OK', 'OK', answer], strict=True)
    ])
    usage = [TokenUsage(run_id=rid, purpose='chat', status='completed', input_tokens=110_000, cached_input_tokens=109_900)
             for rid in runs]
    usage.append(TokenUsage(run_id=runs[0], purpose='compaction', status='completed', input_tokens=100, cached_input_tokens=cached))
    db = AsyncMock(add_all=Mock())
    db.get.return_value = Mock(execution_agent_id=None)
    pending = TokenUsage(run_id=runs[0], purpose='compaction', status='pending')
    summaries = ['Synthetic handoff'] if compacted else []
    db.scalars.side_effect = [[], summaries, summaries, Mock(all=Mock(return_value=[*usage[:-1], pending])),
                              Mock(all=Mock(return_value=usage))]
    monkeypatch.setattr(session_cache_eval.asyncio, 'sleep', AsyncMock())

    @asynccontextmanager
    async def session_factory():
        yield db

    monkeypatch.setattr(session_cache_eval, 'AsyncSessionFactory', session_factory)
    assert await session_cache_eval.run(args) == int(cached is None or not reference or not image)
    assert [len(call.kwargs['files']) for call in evaluator.client.post.await_args_list] == [8, 1]
    with Image.open(io.BytesIO(evaluator.client.post.await_args.kwargs['files'][0][1][1])) as probe:
        assert (probe.getpixel((32, 48)), probe.getpixel((96, 48))) == ((255, 0, 0), (0, 0, 255))
    assert 'CEDARFINCH' in db.add_all.call_args.args[0][0].content
    assert 'CEDARFINCH' not in evaluator._json.await_args.kwargs['payload']['content']
    rows = json.loads(output.read_text())['records']
    assert [row['chatAndCompactionUncachedInputTokens'] for row in rows] == [120 if cached is not None else None, 100, 100]
    assert (rows[-1]['referenceRetained'], rows[-1]['latestImageMatched']) == (reference, image)
    assert rows[-1]['recallScope'] == ('post-checkpoint' if compacted else 'rotation-only')
    assert (rows[-1]['projectionThreadCpuMs'], rows[-1]['historyLoadThreadCpuMs'], rows[-1]['chatAttempts']) == (12, 9, 1)


@pytest.mark.parametrize("input_tokens,final_round,batch_reads,follow_send,passed", [
    (270_000, 3, False, None, True), (None, 3, False, None, False),
    (270_000, None, False, None, False), (270_000, 3, True, None, False),
    (90_000, 3, False, 'full', True), (90_000, 3, False, 'delta', False),
    (90_000, 3, False, 'model', True),
])
async def test_sequential_reads_require_one_call_per_round_and_measured_size(
    monkeypatch, tmp_path, input_tokens, final_round, batch_reads, follow_send, passed,
):
    http = follow_send == 'model'
    evaluator = SessionCacheEvaluator(Namespace(history_batches=2, tool_rounds=2, media_rotation=False,
                                                adapter='openai-compatible' if http else 'openai-codex',
                                                follow_up_transport='http' if http else 'reconnect' if follow_send else None))
    evaluator.trigger = 231_200
    evaluator._json = AsyncMock(side_effect=[{"preferredExecutionAgentId": None}, {"session": {"id": str(uuid4())}}, {}])
    evaluator._send = AsyncMock(return_value=uuid4())
    evaluator._record = AsyncMock(side_effect=[
        {"passed": True, "inputTokens": input_tokens, "modelRequest": final_round},
        {"passed": True, "modelRequest": 1, "cacheComparison": {"comparison": "append"}},
    ])
    if follow_send:
        ledger = str(tmp_path / 'ledger')
        session_cache_eval.initialize(ledger, 0 if http else 4, 0, compatible=4 if http else 0)
        monkeypatch.setenv('MATO_LOOP_CACHE_EVAL_LEDGER', ledger)
        monkeypatch.setattr(session_cache_eval.asyncio, 'sleep', AsyncMock())

        sends = iter([['model'] * 3 if http else ['full', 'delta', 'delta'], [follow_send]])

        def send(_sid, _prompt):
            for kind in next(sends):
                session_cache_eval.reserve(ledger, 'compatible' if http else 'codex', kind)
            return uuid4()

        evaluator._send.side_effect = send
    db = AsyncMock(add_all=Mock())
    db.scalar.return_value = 0

    @asynccontextmanager
    async def session_factory():
        yield db

    async def run_records(_query):
        ids = [str(record.id) for record in db.add_all.call_args.args[0] if record.role == "tool"]
        reads = [{"name": "session_tool_result_read", "arguments": {"message_id": id_}} for id_ in ids]
        calls = [reads, [{"name": "shell_run", "arguments": {}}]] if batch_reads else [[read] for read in reads]
        return [Message(role="assistant", tool_calls=batch, provider_data={"_matoloop": {"performance": {
                    "modelRequest": i, "cacheComparison": {"comparison": "append" if i > 1 else "first-observation"},
                }}})
                for i, batch in enumerate(calls, 1)] + [
            Message(role="tool", content=f'{{"messageId":"{id_}"}}', provider_data={"_matoloop": {"toolName": "session_tool_result_read"}})
            for id_ in ids
        ]

    db.scalars.side_effect = run_records
    monkeypatch.setattr(session_cache_eval, "AsyncSessionFactory", session_factory)
    rows = await evaluator.long_history()
    assert (len(rows), rows[-1]["passed"], rows[0]["inputTokens"]) == (2 if follow_send else 1, passed, input_tokens)


async def test_backend_rejects_eval_ledger_outside_dev(monkeypatch, tmp_path):
    from mato_loop_backend import app

    monkeypatch.setattr(app.runtime_config, 'environment', 'production')
    monkeypatch.setattr(app.runtime_config, 'cache_eval_ledger', str(tmp_path / 'ledger'))
    with pytest.raises(RuntimeError, match='requires the dev environment'):
        async with app._application_lifespan(app.app):
            pytest.fail('Backend started without its configured send guard')

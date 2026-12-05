from argparse import Namespace
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from mato_loop_backend import session_cache_eval
from mato_loop_backend.models import Message, UserAccount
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


async def test_prepare_uses_general_profile_for_ai_defaults(monkeypatch) -> None:
    user = UserAccount(id=uuid4(), username="developer", is_active=True)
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
    path = tmp_path / 'ledger'
    session_cache_eval.initialize(path, 0, 1)
    session_cache_eval.reserve(path, 'copilot', 'auxiliary')
    with pytest.raises(RuntimeError, match='budget exhausted'):
        session_cache_eval.reserve(path, 'copilot', 'model')


def test_first_checkpoint_requires_cache_reads_on_the_result_that_was_kept():
    accepted = {"acceptedPrefix": True, "cachedInputTokens": None}
    rows = [{"acceptedSummaries": [accepted], "compactionUsage": [{"cachedInputTokens": 123_000}]}]
    assert not session_cache_eval._accepted_summaries_hit_cache(rows)
    accepted["cachedInputTokens"] = 0
    assert not session_cache_eval._accepted_summaries_hit_cache(rows)
    accepted["cachedInputTokens"] = 123_000
    assert session_cache_eval._accepted_summaries_hit_cache(rows)


@pytest.mark.parametrize("input_tokens,final_round,batch_reads,passed", [
    (270_000, 3, False, True), (None, 3, False, False),
    (270_000, None, False, False), (270_000, 3, True, False),
])
async def test_sequential_reads_require_one_call_per_round_and_measured_size(monkeypatch, input_tokens, final_round, batch_reads, passed):
    evaluator = SessionCacheEvaluator(Namespace(history_batches=2, tool_rounds=2))
    evaluator._json = AsyncMock(side_effect=[{"preferredExecutionAgentId": None}, {"session": {"id": str(uuid4())}}, {}])
    evaluator._send = AsyncMock(return_value=uuid4())
    evaluator._record = AsyncMock(return_value={"passed": True, "inputTokens": input_tokens, "modelRequest": final_round})
    db = AsyncMock()

    @asynccontextmanager
    async def session_factory():
        yield db

    async def run_records(_query):
        ids = [str(record.id) for record in db.add_all.call_args.args[0] if record.role == "tool"]
        reads = [{"name": "session_tool_result_read", "arguments": {"message_id": id_}} for id_ in ids]
        calls = [reads, [{"name": "shell_run", "arguments": {}}]] if batch_reads else [[read] for read in reads]
        return [Message(role="assistant", tool_calls=batch, provider_data={"_matoloop": {"performance": {"modelRequest": i}}})
                for i, batch in enumerate(calls, 1)] + [
            Message(role="tool", content=f'{{"messageId":"{id_}"}}', provider_data={"_matoloop": {"toolName": "session_tool_result_read"}})
            for id_ in ids
        ]

    db.scalars.side_effect = run_records
    monkeypatch.setattr(session_cache_eval, "AsyncSessionFactory", session_factory)
    [row] = await evaluator.long_history()
    assert (row["passed"], row["inputTokens"]) == (passed, input_tokens)


async def test_backend_rejects_eval_ledger_outside_dev(monkeypatch, tmp_path):
    from mato_loop_backend import app

    monkeypatch.setattr(app.runtime_config, 'environment', 'production')
    monkeypatch.setattr(app.runtime_config, 'cache_eval_ledger', str(tmp_path / 'ledger'))
    with pytest.raises(RuntimeError, match='requires the dev environment'):
        async with app._application_lifespan(app.app):
            pytest.fail('Backend started without its configured send guard')

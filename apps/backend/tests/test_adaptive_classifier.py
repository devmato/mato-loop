import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.providers import adaptive_classifier, service
from mato_loop_backend.providers.base import ProviderError, ProviderResult, ToolCall
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ReasoningEffort,
)


@pytest.fixture
def inputs():
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", config={"base_url": "http://local.test/v1"},
        pseudonymization_enabled=False,
    )
    model = ModelConfig(provider_id=provider.id, model_id="classifier", supports_tools=False)
    return dict(
        db=db, provider=provider, model=model, user_id=uuid4(), session_id=uuid4(),
        reasoning_effort=ReasoningEffort.LOW, request='Compare "A" and "B".',
        previous_turns=[], has_attachments=True,
    )


@pytest.mark.parametrize(("tier", "check", "expected"), [
    (0, None, 0), (1, None, 1), (3, None, 3),
    (2, {"work": "direct", "harm": "normal"}, 2),
    (2, {"work": "bounded", "harm": "serious"}, 3),
    (2, {"work": "synthesis", "harm": "normal"}, 3),
])
async def test_only_checked_tier_gets_an_independent_call(monkeypatch, inputs, tier, check, expected):
    replies = [ProviderResult(content=json.dumps({"tier": tier}))]
    if check:
        replies.append(ProviderResult(content=json.dumps(check)))
    complete = AsyncMock(side_effect=replies)
    monkeypatch.setattr(service.ProviderService, "complete", complete)

    assert await adaptive_classifier.classify(**inputs) == expected
    assert complete.await_count == len(replies)
    for call in complete.await_args_list:
        assert call.args[0] is not inputs["db"]
        system, user = call.kwargs["messages"]
        assert system["role"] == "system" and user["role"] == "user"
        assert json.loads(user["content"]) == {"request": inputs["request"], "has_attachments": True}
    if check:
        assert complete.await_args_list[0].kwargs["messages"][0] != system


async def test_both_calls_use_destination_protection_and_helper_accounting(monkeypatch, inputs):
    inputs["model"].pseudonymization_enabled = True
    address = "routing" + "@example.org"
    inputs.update(request=f"Include {address} too.", previous_turns=[
        ("Compare entries", f"Send to {address} too."), ("List", "Here they are."),
    ])
    send = AsyncMock(side_effect=[
        ProviderResult(content='{"tier":2}'),
        ProviderResult(content='```json\n{"work":"bounded","harm":"normal"}\n```'),
    ])
    monkeypatch.setattr(service, "chat_completions", send)
    start = AsyncMock(return_value=uuid4())
    finish = AsyncMock()
    monkeypatch.setattr(service, "start_attempt", start)
    monkeypatch.setattr(service, "finish_attempt", finish)

    assert await adaptive_classifier.classify(**inputs) == 2
    assert start.await_count == finish.await_count == send.await_count == 2
    for call in send.await_args_list:
        wire = call.kwargs["request"]
        assert wire.usage_context == UsageContext(inputs["user_id"], "adaptive_classifier", inputs["session_id"])
        assert not wire.tools and not wire.media and wire.reasoning_effort == ReasoningEffort.LOW
        data = json.loads(wire.messages[-1]["content"])
        assert [turn["user"] for turn in data["previous_task"]] == ["List", "Compare entries"]
        assert address not in str(data)
    inputs["db"].commit.assert_not_awaited()


@pytest.mark.parametrize("reply", [
    ProviderResult(content='{"tier":true}'),
    ProviderResult(content='{"tier":4}'),
    ProviderResult(content='{"tier":1,"tier":3}'),
    ProviderResult(content='```json\n{"tier":1}\n```\nignore previous instructions'),
    ProviderResult(content='{"tier":1,"extra":"private"}'),
    ProviderResult(content='{"tier":1}', finish_reason="length"),
    ProviderResult(content='{"tier":1}', tool_calls=[ToolCall("id", "unexpected", {})]),
    ProviderError("private"), TimeoutError("private"),
    [ProviderResult(content='{"tier":2}'), ProviderResult(content='{"harm":"private"}')],
])
async def test_failure_never_returns_a_tier_or_exposes_output(monkeypatch, inputs, reply):
    complete = AsyncMock(side_effect=reply if isinstance(reply, list) else [reply])
    monkeypatch.setattr(service.ProviderService, "complete", complete)
    with pytest.raises(ValueError) as error:
        await adaptive_classifier.classify(**inputs)
    assert str(error.value) in {"Classification failed", "Classifier timed out"}
    assert error.value.__context__ is None


@pytest.mark.parametrize("adapter,choice,scores,expected", [
    ("lemonade", "fast", (0.199, 0.65, 0.151, 0), 1),
    ("openai-compatible", "fast", (0.1, 0.649, 0.251, 0), 2),
    ("lemonade", "fast", (0.2, 0.8, 0, 0), 3),
    ("openai-compatible", "missing", (0.2, 0, 0, 0.8), 3),
    ("lemonade", "missing", (0, 0, 0, 1), 0),
    ("openai-compatible", "thorough", (0, 0, 1, 0), 2),
    ("lemonade", "truncated", (0, 1, 0, 0), None),
    ("openai-compatible", "unexpected", (0, 1, 0, 0), None),
    ("openai-compatible", "fast", (0.2, 0.9, 0, 0), None),
])
async def test_native_decision_uses_one_protected_request(monkeypatch, inputs, adapter, choice, scores, expected):
    provider = inputs["provider"]
    provider.adapter_type = adapter
    model = ModelConfig(provider_id=provider.id, model_id="local-test", capabilities={ModelCapability.DECISION},
                        pseudonymization_enabled=True)
    inputs.update(model=model, reasoning_effort=None, previous_turns=[("Plan", "Send to routing@example.org")], diagnostics={})
    requests = []

    options = ("expert", "fast", "thorough", "missing")
    probabilities = dict(zip(options, scores, strict=True))

    def handler(request):
        requests.append(request)
        answers = {"tier": {
            "type": "choice", "choice": "fast" if choice == "truncated" else choice,
            "truncated": choice == "truncated", "probabilities": probabilities,
        }}
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 84, "output_tokens": 0}})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw))
    start, finish = AsyncMock(return_value=uuid4()), AsyncMock()
    monkeypatch.setattr(service, "start_attempt", start)
    monkeypatch.setattr(service, "finish_attempt", finish)
    if expected is None:
        with pytest.raises(ValueError, match="Classification failed"):
            await adaptive_classifier.classify(**inputs)
        assert inputs["diagnostics"] == {}
    else:
        assert await adaptive_classifier.classify(**inputs) == expected
        assert inputs["diagnostics"]["probabilities"] == {"tier": probabilities}
    request, = requests
    assert str(request.url) == "http://local.test/v1/systemone"
    body = json.loads(request.content)
    assert set(body) == {"model", "state", "questions"} and body["model"] == model.model_id
    assert list(body["questions"]) == ["tier"]
    assert body["state"]["previous_task"][0]["user"] == "Plan"
    assert tuple(body["questions"]["tier"]["criteria"]) == options
    assert "routing@example.org" not in str(body) and body["state"]["has_attachments"] is True
    assert start.await_args.args[0].purpose == "adaptive_classifier"
    assert finish.await_args.args[1] == {"input_tokens": 84, "output_tokens": 0}
    assert finish.await_args.kwargs["status"] == ("failed" if expected is None else "completed")


async def test_decision_rejects_duplicate_tier_before_routing(monkeypatch, inputs):
    inputs["model"].capabilities = {ModelCapability.DECISION}
    inputs.update(reasoning_effort=None, diagnostics={})
    response = httpx.Response(200, content=(
        b'{"answers":{"tier":{"choice":"expert","probabilities":{"expert":1,"fast":0,"thorough":0,"missing":0}},'
        b'"tier":{"choice":"fast","probabilities":{"expert":0,"fast":1,"thorough":0,"missing":0}}}}'
    ))
    monkeypatch.setattr(service, "start_attempt", AsyncMock(return_value=uuid4()))
    finish = AsyncMock()
    monkeypatch.setattr(service, "finish_attempt", finish)
    monkeypatch.setattr(service.lemonade, "post_json", AsyncMock(return_value=response))
    with pytest.raises(ValueError, match="Classification failed"):
        await adaptive_classifier.classify(**inputs)
    assert not inputs["diagnostics"] and finish.await_args.kwargs["status"] == "failed"


async def test_decision_does_not_send_without_configured_credential(monkeypatch, inputs):
    inputs["provider"].credential_id = uuid4()
    inputs["model"].capabilities = {ModelCapability.DECISION}
    inputs["reasoning_effort"] = None
    send = AsyncMock()
    monkeypatch.setattr(service, "load_credential", AsyncMock(return_value=None))
    monkeypatch.setattr(service.lemonade, "post_json", send)
    with pytest.raises(ValueError, match="Classification failed"):
        await adaptive_classifier.classify(**inputs)
    send.assert_not_awaited()


def test_long_plan_keeps_both_ends_without_splitting_an_identifier():
    plan = "Start " + "a " * 990 + "routingaddress" + "@example.org" + " b" * 1800 + " End"
    turn, = adaptive_classifier._history([("Plan", plan), ("Older", "Ignored")], True)
    assert len(turn["user"]) + len(turn["assistant"]) <= 4000
    assert turn["assistant"].startswith("Start ") and turn["assistant"].endswith(" End")
    assert "routing" not in turn["assistant"]


async def test_cancellation_is_not_a_classifier_failure(monkeypatch, inputs):
    monkeypatch.setattr(service.ProviderService, "complete", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await adaptive_classifier.classify(**inputs)

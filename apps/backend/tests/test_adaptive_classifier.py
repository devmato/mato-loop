import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.providers import adaptive_classifier, service
from mato_loop_backend.providers.base import ProviderError, ProviderResult, ToolCall
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig, ReasoningEffort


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
        previous_task=None, has_attachments=True,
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
    inputs.update(request=f"Include {address} too.", previous_task=f"Compare entries for {address}.")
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
        assert data["previous_task"].startswith("Compare entries")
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


async def test_cancellation_is_not_a_classifier_failure(monkeypatch, inputs):
    monkeypatch.setattr(service.ProviderService, "complete", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(asyncio.CancelledError):
        await adaptive_classifier.classify(**inputs)

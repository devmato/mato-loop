from uuid import uuid4

import pytest

from mato_loop_backend.agent.context import (
    ContextManager,
    ContextObservations,
    freeze_turn_context,
    runtime_context_message,
)
from mato_loop_backend.agent.projection import ContextProjection
from mato_loop_backend.models import Message
from mato_loop_backend.providers.openai_compatible import (
    _responses_body,
    _responses_input,
    _responses_result,
)
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig


@pytest.mark.parametrize("name", ["memory_write", "render_openscad"])
def test_hidden_workflow_keeps_textless_output_order(name):
    scope = {"adapterType": "openai-codex"}
    output = [{"type": "function_call", "name": name, "call_id": "c", "arguments": "{}"},
              {"type": "reasoning", "encrypted_content": "opaque", "summary": []}]
    result = _responses_result({"output": output})
    data = ContextManager.response_data({**result.provider_data, "continuation_scope": scope},
                                        hide_draft=True, content=result.content)
    row = {"role": "assistant", "tool_calls": [{"id": "c", "name": name, "arguments": {}}], "provider_data": data}
    assert _responses_input([row], scope) == output


@pytest.mark.parametrize("outcome", ["empty", "continuation", "reply"])
async def test_reasoning_update_stays_at_dispatch_before_retry_or_reply(outcome):
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", pseudonymization_enabled=False)
    model = ModelConfig(
        provider_id=provider.id, model_id="openai-codex/gpt-6.1-sol",
        discovery_metadata={"reasoning_efforts": ["low", "high"], "supports_reasoning_effort_updates": True},
    )
    destination = ProviderService.context_destination(provider, provider.trust_level, False)
    observations = ContextObservations(destination=destination)
    records = [Message(id=uuid4(), role="user", content="Start")]

    async def dispatch(effort):
        messages = ContextManager.project_fixture("System", records, observations=observations)
        prepared = await ProviderService.prepare_request(
            provider=provider, model=model, tools=[], messages=messages, reasoning_effort=effort,
        )
        freeze_turn_context(records, ContextProjection(messages, 0, 0, prepared_request=prepared))
        return prepared.request

    def reply(request):
        records.append(Message(id=uuid4(), role="assistant", content="OK",
                               provider_data={"reasoning_configuration": request.reasoning_configuration}))

    reply(await dispatch("low"))
    records.append(Message(id=uuid4(), role="user", content="Think harder"))
    changed = await dispatch("high")
    before = _responses_body(changed)["input"]
    suffix = []
    if outcome == "empty":
        observations.values["model repair"] = "Answer the request."
        suffix.append(runtime_context_message(observations.values["model repair"]))
    else:
        if outcome == "reply":
            reply(changed)
            suffix.append({"role": "assistant", "content": "OK"})
        records.append(Message(id=uuid4(), role="user", content="Continue"))
        suffix.append({"role": "user", "content": "Continue"})

    after = _responses_body(await dispatch("low" if outcome == "reply" else "high"))
    updates = {len(suffix): ("low",)} if outcome == "reply" else {}
    assert (before[-1], after["reasoning"]["effort"], after["input"]) == (
        {"type": "configuration_update", "reasoning": {"effort": "high"}},
        "low", [*before, *_responses_input(suffix, configuration_updates=updates)],
    )

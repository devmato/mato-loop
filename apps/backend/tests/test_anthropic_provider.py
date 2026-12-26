import json

import httpx
import pytest

from mato_loop_backend.privacy import RequestPseudonymizer
from mato_loop_backend.providers import anthropic, openai_compatible
from mato_loop_backend.providers.base import ProviderError, ProviderMedia, ProviderRequest
from mato_loop_backend.providers.reasoning import reasoning_profile
from mato_loop_backend.settings.models import ReasoningEffort


def test_anthropic_discovery_preserves_documented_capabilities():
    supported = {"supported": True}
    model = anthropic._model({
        "id": "claude-haiku-5-5", "max_input_tokens": 200_000, "max_tokens": 64_000,
        "capabilities": {
            "image_input": supported,
            "pdf_input": supported,
            "effort": {**supported, "low": supported, "high": supported},
            "thinking": {"types": {"adaptive": supported, "disabled": supported}},
        },
    })
    assert model.metadata["context_length"] == 200_000
    assert model.metadata["anthropic_max_output_tokens"] == 64_000
    assert model.metadata["input_modalities"] == ["image", "pdf", "text"]
    assert reasoning_profile(model.id, model.metadata).options == (ReasoningEffort.NONE, ReasoningEffort.LOW, ReasoningEffort.HIGH)


@pytest.mark.parametrize("stream", [False, True])
async def test_anthropic_messages_round_trip(monkeypatch, stream):
    blocks = [
        {"type": "thinking", "thinking": "Plan", "signature": "signed"},
        {"type": "text", "text": "Checking"},
        {"type": "tool_use", "id": "toolu_a", "name": "probe", "input": {"label": "a"}},
        {"type": "tool_use", "id": "toolu_b", "name": "probe", "input": {}},
    ]
    input_usage = {"input_tokens": 7, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 3}
    output_usage = {"output_tokens": 24, "output_tokens_details": {"thinking_tokens": 19}}
    events = [{"type": "message_start", "message": {"usage": input_usage}}]
    for index, (block, deltas) in enumerate(zip([
        {"type": "thinking", "thinking": "", "signature": ""}, {"type": "text", "text": ""},
        {**blocks[2], "input": {}}, blocks[3],
    ], [
        [{"type": "thinking_delta", "thinking": "Plan"}, {"type": "signature_delta", "signature": "signed"}],
        [{"type": "text_delta", "text": "Checking"}],
        [{"type": "input_json_delta", "partial_json": '{"label":'}, {"type": "input_json_delta", "partial_json": '"a"}'}],
        [],
    ], strict=True)):
        events.append({"type": "content_block_start", "index": index, "content_block": block})
        events.extend({"type": "content_block_delta", "index": index, "delta": delta} for delta in deltas)
        events.append({"type": "content_block_stop", "index": index})
    events += [{"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": output_usage}, {"type": "message_stop"}]
    sent = []

    def send(http_request):
        assert str(http_request.url) == f"{anthropic.BASE_URL}/messages"
        assert http_request.headers["x-api-key"] == "fake-key"
        sent.append(json.loads(http_request.content))
        if stream:
            return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))
        return httpx.Response(200, json={"content": blocks, "stop_reason": "tool_use", "usage": input_usage | output_usage})

    client = httpx.AsyncClient
    monkeypatch.setattr(anthropic.httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(send)))
    protector = RequestPseudonymizer(key=b"p" * 32)
    source = [{"role": "system", "content": "Host"}, {"role": "user", "content": "Probe anna@example.com"}]
    request = ProviderRequest(
        "claude-haiku-5-5", protector.protect_messages(source),
        tools=[{"name": "probe", "parameters": {"type": "object"}}], stream=stream,
        supports_parallel_tool_calls=True, continuation_scope={"pseudonymizationKey": protector.replay_scope_id()},
        enable_thinking=True, reasoning_effort=ReasoningEffort.LOW, anthropic_system_updates=True,
    )
    execute = await anthropic.operation(None, None, None, None, "fake-key", "messages", request, None, None)
    result = await execute()
    assert sent[0]["tools"][0]["cache_control"] == sent[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent[0]["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert result.content == "Checking" and result.reasoning.text == "Plan"
    assert result.usage == {"input_tokens": 20, "cached_input_tokens": 10, "cache_write_input_tokens": 3,
                            "output_tokens": 24, "total_tokens": 44, "reasoning_tokens": 19}

    history = source + [
        {"role": "assistant", "content": result.content,
         "provider_data": {**result.provider_data, "continuation_scope": request.continuation_scope},
         "tool_calls": [{"id": call.id, "name": call.name, "arguments": call.arguments} for call in result.tool_calls]},
        {"role": "tool", "tool_call_id": "toolu_a", "content": "First result"},
        {"role": "system", "content": "Host update"},
        {"role": "tool", "tool_call_id": "toolu_b", "content": "Second result"},
    ]
    request.messages = RequestPseudonymizer(key=b"p" * 32).protect_messages(
        history, replay_scope=request.continuation_scope, replay_fields=(anthropic.REPLAY_KEY,),
    )
    request.media = [ProviderMedia(5, "image/png", data_url="data:image/png;base64,abc=")]
    body = anthropic.messages_body(request)
    assert body["messages"][1]["content"] == blocks
    assert [block["tool_use_id"] for block in body["messages"][2]["content"]] == ["toolu_a", "toolu_b"]
    assert body["messages"][2]["content"][1]["content"][1]["source"]["data"] == "abc="
    assert body["messages"][3] == {"role": "system", "content": [{"type": "text", "text": "Host update",
                                                                  "cache_control": {"type": "ephemeral"}}]}
    request.messages[1]["content"] = "Changed protected input"
    assert anthropic.messages_body(request)["messages"][1]["content"] == blocks[1:]
    monkeypatch.setitem(openai_compatible._MEDIA_REQUEST_BYTES, "api.anthropic.com", 64)
    with pytest.raises(ProviderError, match="Media request exceeds provider limit"):
        await execute()


@pytest.mark.parametrize("value", [False, 0, []])
def test_anthropic_non_object_input_is_not_a_valid_empty_call(value):
    result = anthropic._result({"stop_reason": "tool_use", "content": [
        {"type": "tool_use", "id": "a", "name": "probe", "input": value},
    ]})
    call, = result.tool_calls
    assert (call.arguments_status, call.arguments) == ("non_object", {})


@pytest.mark.parametrize("case", ["truncated", "gap", "conflict", "wrong_stop", "changed_stop"])
async def test_anthropic_incomplete_or_conflicting_stream_does_not_return_tool_calls(case):
    async def events():
        index = 1 if case == "gap" else 0
        block = {"type": "tool_use", "id": "a", "name": "probe", "input": {"value": 1}}
        yield {"type": "message_start", "message": {}}
        yield {"type": "content_block_start", "index": index, "content_block": block}
        if case == "conflict":
            yield {"type": "content_block_delta", "index": index,
                   "delta": {"type": "input_json_delta", "partial_json": '{"value":true}'}}
        yield {"type": "content_block_stop", "index": index}
        if case != "truncated":
            if case in ("wrong_stop", "changed_stop"):
                yield {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
            if case != "wrong_stop":
                yield {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}
            yield {"type": "message_stop"}

    with pytest.raises(ProviderError) as error:
        await anthropic._stream_result(events(), ProviderRequest("claude", []), None, None)
    assert error.value.public_code == ("provider.connectionInterrupted" if case == "truncated" else "provider.invalidResponse")

import json
import logging

import httpx
import pytest

from mato_loop_backend.providers.base import ProviderError, ProviderMedia, ProviderRequest
from mato_loop_backend.providers.openai_compatible import (
    _chat_body,
    _chat_messages,
    _ensure_success,
    _normalize_finish_reason,
    _responses_body,
    _responses_finish_reason,
    _responses_input,
    _responses_result,
    chat_completions,
    responses_api,
)


def test_chat_messages_convert_internal_tool_calls() -> None:
    messages = _chat_messages(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call-1", "name": "read_file", "arguments": {"path": "README.md"}}
                ],
            },
            {"role": "tool", "content": "content", "tool_call_id": "call-1"},
        ]
    )

    assert messages[0]["tool_calls"][0]["function"] == {
        "name": "read_file",
        "arguments": '{"path": "README.md"}',
    }
    assert messages[1]["tool_call_id"] == "call-1"


@pytest.mark.parametrize("convert", [_chat_messages, _responses_input])
def test_tool_argument_serialization_is_stable_across_key_order(convert) -> None:
    call = {"id": "call-1", "name": "read", "arguments": {"root": "files", "path": "probe.txt"}}
    messages = [{"role": "assistant", "content": "", "tool_calls": [call]}]
    original = convert(messages)
    call["arguments"] = {"path": "probe.txt", "root": "files"}

    assert convert(messages) == original


def test_chat_messages_merge_leading_system_messages() -> None:
    messages = _chat_messages(
        [
            {"role": "system", "content": "Host prompt"},
            {"role": "system", "content": "Compacted history"},
            {"role": "user", "content": "Continue"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call-1", "name": "web_search", "arguments": {"query": "news"}}
                ],
            },
            {"role": "tool", "content": "result", "tool_call_id": "call-1"},
        ]
    )

    assert [message["role"] for message in messages] == [
        "system", "user", "assistant", "tool",
    ]
    assert messages[0]["content"] == "Host prompt\n\nCompacted history"
    assert messages[-1]["tool_call_id"] == "call-1"


def test_responses_input_keeps_function_call_and_output() -> None:
    items = _responses_input(
        [
            {"role": "system", "content": "Be precise."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call-1", "name": "list_directory", "arguments": {"path": "."}}
                ],
            },
            {"role": "tool", "content": "[]", "tool_call_id": "call-1"},
        ]
    )

    assert items[0] == {"role": "developer", "content": "Be precise."}
    assert items[1]["type"] == "function_call"
    assert items[2] == {"type": "function_call_output", "call_id": "call-1", "output": "[]"}


def test_provider_protocols_keep_memory_in_user_input() -> None:
    messages = [
        {"role": "system", "content": "Stable host prompt"},
        {"role": "user", "content": "[Host memory context begins]\nDynamic memory context\n[Host memory context ends]\n\nQuestion"},
    ]

    assert _chat_messages(messages) == messages
    body = _responses_body(ProviderRequest("test", messages))
    assert "instructions" not in body
    assert body["input"] == [
        {"role": "developer", "content": "Stable host prompt"},
        {
            "role": "user",
            "content": [{"type": "input_text", "text": messages[1]["content"]}],
        },
    ]


def test_media_follows_complete_parallel_tool_result_block_for_both_protocols() -> None:
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call-1", "name": "capture", "arguments": {}},
                {"id": "call-2", "name": "inspect", "arguments": {}},
            ],
        },
        {"role": "tool", "content": "captured", "tool_call_id": "call-1"},
        {"role": "tool", "content": "inspected", "tool_call_id": "call-2"},
    ]
    media = [
        ProviderMedia(
            message_index=1,
            mime_type="image/png",
            data_url="data:image/png;base64,aW1hZ2U=",
            status="ready",
        )
    ]

    chat = _chat_messages(messages, media=media)
    responses = _responses_input(messages, media=media)

    assert [item["role"] for item in chat] == ["assistant", "tool", "tool", "user"]
    tool_media_marker = (
        "[Tool-result media for internal inspection. It belongs to the preceding tool result "
        "and is not a new user message or upload. Inspect it and correct the result if needed "
        "before replying.]"
    )
    assert chat[-1]["content"] == [
        {"type": "text", "text": tool_media_marker},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,aW1hZ2U="},
        },
    ]
    assert [item.get("type") for item in responses] == [
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
        None,
    ]
    assert responses[-1]["content"][1] == {
        "type": "input_image",
        "image_url": "data:image/png;base64,aW1hZ2U=",
    }
    assert responses[-1]["content"][0] == {
        "type": "input_text",
        "text": tool_media_marker,
    }


def test_unavailable_media_becomes_text_marker_without_image_payload() -> None:
    messages = [{"role": "tool", "content": "captured", "tool_call_id": "call-1"}]
    media = [ProviderMedia(message_index=0, mime_type="image/png")]

    chat = _chat_messages(messages, media=media)
    responses = _responses_input(messages, media=media)

    assert [part["type"] for part in chat[1]["content"]] == ["text", "text"]
    assert [part["type"] for part in responses[1]["content"]] == [
        "input_text",
        "input_text",
    ]
    assert "data:" not in json.dumps({"chat": chat, "responses": responses})


def test_chat_messages_serialize_vllm_audio_and_video_parts() -> None:
    request = ProviderRequest(
        model="multimodal",
        messages=[{"role": "user", "content": "Beschreibe die Medien"}],
        media=[
            ProviderMedia(
                message_index=0,
                mime_type="video/mp4",
                data_url="data:video/mp4;base64,dmlkZW8=",
                status="ready",
                modality="video",
            ),
            ProviderMedia(
                message_index=0,
                mime_type="audio/wav",
                data_base64="YXVkaW8=",
                format="wav",
                status="ready",
                modality="audio",
            ),
        ],
    )

    content = _chat_body(request)["messages"][-1]["content"]

    assert content[0] == {"type": "text", "text": "[Session media]"}
    assert content[1] == {
        "type": "video_url",
        "video_url": {"url": "data:video/mp4;base64,dmlkZW8="},
    }
    assert content[2] == {
        "type": "input_audio",
        "input_audio": {"data": "YXVkaW8=", "format": "wav"},
    }
    with pytest.raises(ProviderError, match="Responses API"):
        _responses_body(request)

    request.media = [request.media[1]]
    request.continuation_scope = {"adapterType": "openai-codex"}
    assert _responses_body(request)["input"][-1]["content"][-1] == {
        "type": "input_audio",
        "audio_url": "data:audio/wav;base64,YXVkaW8=",
    }


def test_responses_input_replays_reasoning_before_assistant_output() -> None:
    scope = {
        "adapterType": "openai-compatible",
        "providerId": "provider-1",
        "modelConfigId": "model-1",
        "credentialId": None,
        "endpoint": "https://provider.test/v1",
    }
    items = _responses_input(
        [
            {
                "role": "assistant",
                "content": "Ergebnis",
                "provider_data": {
                    "responses_output_items": [{"type": "reasoning", "encrypted_content": "encrypted"}],
                    "continuation_scope": scope,
                },
            },
        ],
        scope,
    )

    assert items == [
        {"type": "reasoning", "summary": [], "encrypted_content": "encrypted"},
        {"role": "assistant", "content": [{"type": "output_text", "text": "Ergebnis"}]},
    ]


@pytest.mark.parametrize("legacy,empty_block", [(False, False), (False, True), (True, False)])
def test_responses_input_does_not_split_same_length_edit_using_saved_boundaries(legacy, empty_block) -> None:
    scope = {"adapterType": "openai-codex"}
    original = [{"role": "assistant", "phase": "final_answer", "content": [
        {"type": "output_text", "text": "one"}, {"type": "output_text", "text": "two"},
    ]}]
    if empty_block:
        original[0]["content"].insert(0, {"type": "output_text", "text": ""})
    data = {"continuation_scope": scope}
    if legacy:
        data["responses_output_items"] = original
    else:
        result = _responses_result({"output": [{"type": "message", **original[0]}]}, streamed_text="one")
        data.update(result.provider_data)
        assert "responses_output_items" not in data
        assert _responses_input([{"role": "assistant", "content": result.content, "provider_data": data}], scope) == original
    edited = {"role": "assistant", "content": "edited", "provider_data": data}

    assert _responses_input([edited], scope) == [
        {"role": "assistant", "content": [{"type": "output_text", "text": "edited"}]},
    ]


def test_responses_input_reconstructs_persisted_tool_round() -> None:
    scope = {"adapterType": "openai-codex", "providerId": "provider-1"}
    items = _responses_input(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "name": "webfetch",
                        "arguments": {"url": "https://example.com/watch?REDACTED"},
                    }
                ],
                "provider_data": {
                    "continuation_scope": scope,
                    "reasoning_encrypted_content": "legacy-encrypted",
                    "responses_output_items": [
                        {
                            "id": "rs-reasoning",
                            "type": "reasoning",
                            "encrypted_content": "encrypted",
                        },
                        {
                            "type": "function_call",
                            "call_id": "call-1",
                            "name": "webfetch",
                            "arguments": '{"url":"https://example.com/watch?REDACTED"}',
                        },
                    ],
                },
            },
            {
                "role": "tool",
                "content": '{"error":{"code":"webfetch.tlsFailed"}}',
                "tool_call_id": "call-1",
            },
        ],
        scope,
    )

    assert items == [
        {
            "id": "rs-reasoning",
            "type": "reasoning",
            "summary": [],
            "encrypted_content": "encrypted",
        },
        {
            "type": "function_call",
            "call_id": "call-1",
            "name": "webfetch",
            "arguments": '{"url": "https://example.com/watch?REDACTED"}',
        },
        {
            "type": "function_call_output",
            "call_id": "call-1",
            "output": '{"error":{"code":"webfetch.tlsFailed"}}',
        },
    ]


@pytest.mark.parametrize("convert,field,item", [
    (_responses_input, "responses_output_items", {"type": "reasoning", "summary": [{"type": "summary_text", "text": "ok"}], "encrypted_content": "opaque"}),
    (_chat_messages, "chat_reasoning_details", {"type": "reasoning.text", "id": "step", "metadata": {"value": "ok", "k": 1}}),
])
def test_replay_preserves_serialized_prefix_after_jsonb_key_reordering(convert, field, item) -> None:
    scope = {"adapterType": "openai-compatible"}

    def serialized(reasoning):
        data = {"continuation_scope": scope, field: [reasoning]}
        return json.dumps(convert([{"role": "assistant", "provider_data": data}], scope))

    assert serialized(item) == serialized(json.loads(json.dumps(item, sort_keys=True)))


def test_gpt_5_6_responses_replay_normalizes_summary_and_omits_context() -> None:
    scope = {"adapterType": "openai-codex", "providerId": "provider-1"}
    request = ProviderRequest(
        model="gpt-5.6-sol",
        messages=[
            {
                "role": "assistant",
                "content": "Ergebnis",
                "provider_data": {
                    "continuation_scope": scope,
                    "responses_output_items": [
                        {
                            "id": "rs-reasoning",
                            "type": "reasoning",
                            "encrypted_content": "encrypted",
                        },
                        {
                            "id": "msg-assistant",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Ergebnis"}],
                        },
                    ],
                },
            }
        ],
        continuation_scope=scope,
    )

    body = _responses_body(request)

    assert body["input"] == [
        {
            "id": "rs-reasoning",
            "type": "reasoning",
            "summary": [],
            "encrypted_content": "encrypted",
        },
        {
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Ergebnis"}],
        }
    ]
    assert "reasoning" not in body


@pytest.mark.asyncio
async def test_provider_http_error_logs_only_safe_metadata(caplog) -> None:
    response = httpx.Response(
        400,
        request=httpx.Request("POST", "https://provider.test/v1/chat/completions"),
        headers={"X-Request-ID": "request-123"},
        json={
            "error": {
                "type": "invalid_request_error",
                "code": "invalid_value",
                "param": "input[3]",
                "message": "Invalid data:image/png;base64,c2VjcmV0 and Bearer secret-token",
            }
        },
    )

    with caplog.at_level(
        logging.WARNING, logger="mato_loop_backend.providers.openai_compatible"
    ):
        with pytest.raises(ProviderError):
            await _ensure_success(response)

    assert "status=400" in caplog.text
    assert "endpoint='/v1/chat/completions'" in caplog.text
    assert "type='invalid_request_error'" in caplog.text
    assert "code='invalid_value'" in caplog.text
    assert "param='input[3]'" in caplog.text
    assert "request_id='request-123'" in caplog.text
    assert "[data URL redacted]" in caplog.text
    assert "Bearer [redacted]" in caplog.text
    assert "c2VjcmV0" not in caplog.text
    assert "secret-token" not in caplog.text


@pytest.mark.asyncio
async def test_provider_non_json_http_error_logs_bounded_message(caplog) -> None:
    response = httpx.Response(
        400,
        request=httpx.Request("POST", "https://provider.test/v1/chat/completions"),
        text="plain upstream failure " + "x" * 1_000,
    )

    with caplog.at_level(
        logging.WARNING, logger="mato_loop_backend.providers.openai_compatible"
    ):
        with pytest.raises(ProviderError) as exc_info:
            await _ensure_success(response)

    assert exc_info.value.status_code == 400
    assert exc_info.value.public_code == "provider.requestFailed"
    assert "plain upstream failure" in caplog.text
    assert "x" * 501 not in caplog.text


@pytest.mark.parametrize(
    ("error", "expected_code"),
    [
        ({
            "type": "exceed_context_size_error",
            "code": 400,
            "message": "the request exceeds the available context size",
        }, "agent.contextWindowExceeded"),
        ({
            "type": "invalid_request_error",
            "code": 401,
            "message": "Request rejected",
        }, "provider.authenticationFailed"),
    ],
)
async def test_chat_stream_reports_provider_error(monkeypatch, error, expected_code) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"data: {json.dumps({'error': error})}\n\ndata: [DONE]\n\n")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )

    with pytest.raises(ProviderError) as exc_info:
        await chat_completions(
            base_url="http://local.test/v1",
            api_key=None,
            request=ProviderRequest(model="local-model", messages=[], stream=True),
            on_delta=None,
        )

    assert exc_info.value.public_code == expected_code


def test_payloads_convert_model_options_for_each_protocol() -> None:
    request = ProviderRequest(
        model="local-model",
        messages=[{"role": "user", "content": "Hallo"}],
        tools=[{"name": "read_file", "description": "Datei lesen", "parameters": {}}],
        stream=False,
        supports_parallel_tool_calls=True,
        max_output_tokens=512,
        temperature=0.25,
    )

    chat_body = _chat_body(request)
    responses_body = _responses_body(request)

    assert chat_body["max_tokens"] == 512
    assert "max_output_tokens" not in chat_body
    assert responses_body["max_output_tokens"] == 512
    assert "max_tokens" not in responses_body
    assert chat_body["parallel_tool_calls"] is True
    assert responses_body["parallel_tool_calls"] is True
    assert chat_body["tool_choice"] == responses_body["tool_choice"] == "auto"
    assert "strict" not in chat_body["tools"][0]["function"]
    assert responses_body["tools"][0]["strict"] is False
    assert chat_body["temperature"] == responses_body["temperature"] == 0.25
    assert chat_body["stream"] is responses_body["stream"] is False


def test_responses_payload_forwards_optional_prompt_cache_key() -> None:
    request = ProviderRequest(
        model="gpt-5.6",
        messages=[],
        prompt_cache_key="session-1",
    )

    assert _responses_body(request)["prompt_cache_key"] == "session-1"
    request.prompt_cache_key = None
    assert "prompt_cache_key" not in _responses_body(request)


def test_chat_stream_can_request_usage() -> None:
    request = ProviderRequest(
        model="local-model",
        messages=[],
        stream=True,
        include_usage=True,
    )

    assert _chat_body(request)["stream_options"] == {"include_usage": True}

    request.stream = False

    assert "stream_options" not in _chat_body(request)


def test_payloads_omit_tool_options_without_tools_or_capability() -> None:
    request = ProviderRequest(model="local-model", messages=[], tools=[])

    assert "tool_choice" not in _chat_body(request)
    assert "parallel_tool_calls" not in _chat_body(request)
    assert "tool_choice" not in _responses_body(request)
    assert "parallel_tool_calls" not in _responses_body(request)


def test_payloads_forward_required_tool_choice_for_each_protocol() -> None:
    request = ProviderRequest(
        model="local-model",
        messages=[],
        tools=[{"name": "web_search", "parameters": {}}],
        tool_choice="required",
    )

    assert _chat_body(request)["tool_choice"] == "required"
    assert _responses_body(request)["tool_choice"] == "required"

    request.tools = [{"name": "read_file", "parameters": {}}]

    assert "parallel_tool_calls" not in _chat_body(request)
    assert "parallel_tool_calls" not in _responses_body(request)


def test_response_cache_evidence_keeps_only_known_categories():
    result = _responses_result({
        "output": [],
        "prompt_cache_diagnostics": {"type": "cache_miss", "reason": "private", "id": "opaque"},
        "input_transformations": [
            {"type": "reasoning", "action": "removed", "reason": reason, "id": "opaque"}
            for reason in ("prefix_mismatch", "prefix_mismatch", ["private"])
        ],
    })
    assert result.cache_diagnostic == {
        "providerComparison": "cache_miss", "reasoningRemoved": {"prefix_mismatch": 2, "other": 1},
    }


def test_responses_finish_reason_normalizes_output_limit() -> None:
    assert (
        _responses_finish_reason(
            {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        )
        == "length"
    )


def test_chat_finish_reason_normalizes_output_limit() -> None:
    assert _normalize_finish_reason("max_tokens") == "length"
    assert _normalize_finish_reason("max_output_tokens") == "length"
    assert _normalize_finish_reason("stop") == "stop"
    assert _normalize_finish_reason(None) is None


@pytest.mark.parametrize("conflict", ["arguments", "duplicate", "unfinished", "orphan", "text", "index", "identity", "type", "non_object"])
def test_responses_rejects_ambiguous_or_unfinished_calls(conflict) -> None:
    call = {"type": "function_call", "call_id": "c", "name": "lookup", "arguments": "{}"}
    output = [call]
    done = []
    fragments = {}
    if conflict == "arguments":
        done = [{**call, "arguments": '{"key":"other"}'}]
    elif conflict == "non_object":
        call["arguments"] = False
    elif conflict in ("index", "identity", "type"):
        output.insert(0, {**call, "call_id": "other"})
        done = [{**call, "output_index": 0 if conflict == "index" else 1}]
        if conflict == "identity":
            call["id"], done[0]["id"] = "expected", "different"
        if conflict == "type":
            done[0]["type"] = "reasoning"
    elif conflict == "duplicate":
        output.append(call)
    elif conflict == "unfinished":
        call["status"] = "in_progress"
    elif conflict == "text":
        output.insert(0, {"type": "message", "content": [{"type": "output_text", "text": "AC"}]})
    else:
        fragments = {"other": {"name": "lookup", "arguments": "{}"}}

    with pytest.raises(ProviderError) as error:
        _responses_result({"status": "completed", "output": output}, done_items=done, fragments=fragments,
                          streamed_text="AB" if conflict == "text" else "")
    assert error.value.public_code == "provider.invalidResponse"


def test_failed_responses_result_raises_safe_provider_error() -> None:
    with pytest.raises(ProviderError) as exc_info:
        _responses_result({"status": "failed", "error": {"message": "secret upstream"}})

    assert exc_info.value.public_code == "provider.requestFailed"
    assert exc_info.value.status_code is None
    assert "secret upstream" not in str(exc_info.value)


def test_rate_limited_responses_result_preserves_safe_error_code() -> None:
    with pytest.raises(ProviderError) as exc_info:
        _responses_result(
            {
                "status": "failed",
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": "secret upstream",
                },
            }
        )

    assert exc_info.value.public_code == "provider.rateLimited"
    assert exc_info.value.status_code == 429
    assert "secret upstream" not in str(exc_info.value)


async def test_chat_completions_supports_non_streaming(monkeypatch) -> None:
    sent_body = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://local.test/v1/chat/completions"
        sent_body.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "Fertig",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {"name": "read_file", "arguments": '{"path":"a"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            },
        )

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    deltas = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    result = await chat_completions(
        base_url="http://local.test/v1/",
        api_key=None,
        request=ProviderRequest(
            model="local-model",
            messages=[{"role": "user", "content": "Los"}],
            stream=False,
        ),
        on_delta=on_delta,
    )

    assert sent_body["stream"] is False
    assert result.content == "Fertig"
    assert result.tool_calls[0].arguments == {"path": "a"}
    assert result.usage == {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}
    assert result.finish_reason == "tool_calls"
    assert deltas == ["Fertig"]


@pytest.mark.parametrize("case", ["finish", "eof", "malformed", "duplicate", "negative", "boolean", "missing", "same_id", "duplicate_field"])
async def test_chat_stream_requires_complete_unambiguous_tool_batch(monkeypatch, case) -> None:
    first = {"index": 0, "id": "a", "function": {"name": "read", "arguments": "{}"}}
    second = {**first, "index": {"duplicate": 0, "negative": -1, "boolean": True}.get(case, 1), "id": "b"}
    if case == "missing":
        second.pop("index")
    if case == "same_id":
        second["id"] = first["id"]
    choice = {"delta": {"tool_calls": [second, first]}}
    if case != "eof":
        choice["finish_reason"] = "tool_calls"
    body = ("data: {\n\n" if case == "malformed" else "") + f"data: {json.dumps({'choices': [choice]})}\n\n"
    if case == "duplicate_field":
        body = body.replace('"index": 1', '"index": 0, "index": 1')
    if case == "finish":
        delta = {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "read", "arguments": "{"}}]}
        first["function"] = {"arguments": "}"}
        body = "".join(f"data: {json.dumps({'choices': [event]})}\n\n" for event in ({"delta": delta}, choice))
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=transport))
    operation = chat_completions(base_url="https://provider.test", api_key=None,
                                 request=ProviderRequest("local", []), on_delta=None)
    if case == "finish":
        assert [call.id for call in (await operation).tool_calls] == ["a", "b"]
    else:
        with pytest.raises(ProviderError) as error:
            await operation
        assert error.value.public_code == ("provider.connectionInterrupted" if case == "eof" else "provider.invalidResponse")


async def test_minimax_usage_trailer_does_not_repeat_tool_calls(monkeypatch) -> None:
    body = (
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"a","function":{"name":"read","arguments":"{}"}}]}}]}\n\n'
        'data: {"choices":[{"delta":{"role":"assistant","content":""},"finish_reason":"tool_calls"}]}\n\n'
        'data: {"choices":[{"delta":{"role":"assistant","content":""},"finish_reason":"tool_calls"}],'
        '"usage":{"prompt_tokens":458,"completion_tokens":100,"total_tokens":558}}\n\n'
        'data: [DONE]\n\n'
    )
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=transport))
    result = await chat_completions(
        base_url="https://api.minimax.io/v1", api_key=None,
        request=ProviderRequest("MiniMax-M4", [], include_usage=True), on_delta=None,
    )
    assert ([call.id for call in result.tool_calls], result.usage["total_tokens"]) == (["a"], 558)


async def test_chat_stream_preserves_multiline_tool_arguments(monkeypatch) -> None:
    body = (
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call-1",'
        '"function":{"name":"read_file"}}]}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[\n'
        'data: {"index":0,"function":{"arguments":"{\\"path\\":\\"README.md\\"}"}}\n'
        'data: ]}}]}\n\n'
        "data: [DONE]\n\n"
    )
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    result = await chat_completions(
        base_url="http://local.test/v1",
        api_key=None,
        request=ProviderRequest(model="local-model", messages=[], stream=True),
        on_delta=None,
    )

    assert result.tool_calls[0].arguments == {"path": "README.md"}


async def test_responses_json_rejects_duplicate_nested_fields(monkeypatch) -> None:
    body = ('{"output":[{"type":"function_call","call_id":"a","name":"probe",'
            '"arguments":{"value":1,"value":2}}]}')
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=transport))
    with pytest.raises(ProviderError) as error:
        await responses_api(url="https://provider.test", headers={}, on_delta=None,
                            request=ProviderRequest("local", [], stream=False))
    assert error.value.public_code == "provider.invalidResponse"


@pytest.mark.parametrize("delta", [None, "Ant", "Antwort"], ids=["json", "partial-sse", "full-sse"])
async def test_responses_replay_http_output_on_socket_followup(monkeypatch, delta) -> None:
    scope = {"adapterType": "openai-compatible"}
    blocks = [{"type": "output_text", "text": text} for text in ("Ant", "wort")]
    call = {"type": "function_call", "call_id": "call-2", "name": "list_directory", "arguments": "{}"}
    response = {
        "status": "completed",
        "output": [{"type": "message", "phase": "commentary", "content": blocks}, call],
        "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["stream"] is (delta is not None)
        if delta is None:
            return httpx.Response(200, json=response)
        events = [{"type": "response.output_text.delta", "delta": delta},
                  {"type": "response.completed", "response": response}]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))

    received = []

    async def receive(text):
        received.append(text)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    result = await responses_api(
        url="http://local.test/v1/responses",
        headers={"Content-Type": "application/json"},
        request=ProviderRequest(model="local-model", messages=[], stream=delta is not None, continuation_scope=scope),
        on_delta=receive,
    )

    assert received == (["Ant", "wort"] if delta == "Ant" else ["Antwort"])
    assert result.content == "Antwort"
    tool, = result.tool_calls
    assert result.usage == {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}
    assert result.finish_reason == "stop"

    replay = []

    async def socket_events(*, body, **kwargs):
        replay.extend(body["input"])
        yield {"type": "response.completed", "response": {"status": "completed"}}

    monkeypatch.setattr("mato_loop_backend.providers.responses_socket.events", socket_events)
    messages = [
        {"role": "assistant", "content": result.content, "provider_data": {**result.provider_data, "continuation_scope": scope},
         "tool_calls": [{"id": tool.id, "name": tool.name, "arguments": tool.arguments}]},
        {"role": "tool", "tool_call_id": tool.id, "content": "ok"},
    ]
    await responses_api(
        url="http://local.test/v1/responses", headers={}, responses_websocket=True, on_delta=None,
        request=ProviderRequest(model="local-model", messages=messages, continuation_scope=scope),
    )
    assert replay == [
        {"role": "assistant", "phase": "commentary", "content": blocks}, call,
        {"type": "function_call_output", "call_id": "call-2", "output": "ok"},
    ]

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from aiohttp import web
from runtime_helpers import SOURCE_CITATION, _assistant_messages, _runtime_setup, _tool_messages

from mato_loop_backend.providers import cache_diagnostics
from mato_loop_backend.providers import responses_socket as codex_socket
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.openai_compatible import _responses_replay_items


@pytest.mark.usefixtures("skill_library", "skip_provider_backoff")
@pytest.mark.parametrize("adapter_type", ["openai-codex", "github-copilot"])
@pytest.mark.parametrize(("pseudonymization", "outcome"), [
    (False, "disconnect"), (True, "disconnect"), (False, "visible_disconnect"),
    (True, "interleaved_calls"), (True, "split_commentary"), (False, "partial_commentary"), (False, "terminal_call"),
    (False, "incomplete"), (True, "incomplete"),
    (False, "unclassified"), (False, "unclassified_repeated"), (False, "unclassified_after_tool"),
])
async def test_interrupted_tool_round_resumes_without_replaying_tools(
    monkeypatch, unused_tcp_port, adapter_type, outcome, pseudonymization,
):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.models import Message
    from mato_loop_backend.providers import service
    from mato_loop_backend.providers.codex import oauth
    from mato_loop_backend.providers.github_copilot import account
    from mato_loop_backend.settings import AiProviderSettings, SettingsStore
    from mato_loop_backend.tools.catalog import tool_registry

    complete = service.ProviderService.complete_chat
    timeline = Mock()
    monkeypatch.setattr("mato_loop_backend.agent.model_turn.diagnostic_access_active", AsyncMock(return_value=True))
    monkeypatch.setattr("mato_loop_backend.agent.model_turn.schedule_diagnostic_event", timeline)
    monkeypatch.setattr("mato_loop_backend.agent.loop.schedule_diagnostic_event", timeline)
    monkeypatch.setattr("mato_loop_backend.agent.tool_round.schedule_diagnostic_event", timeline)
    codex = adapter_type == "openai-codex"
    model_id = "openai-codex/gpt-6.1-terra" if codex else "gpt-example"
    db, run, _, _, events = await _runtime_setup(monkeypatch, [], model_id=model_id)
    settings = await SettingsStore.load(db, AiProviderSettings)
    provider = settings.providers[0]
    provider.adapter_type, provider.credential_id = adapter_type, uuid4()
    provider.pseudonymization_enabled = pseudonymization
    monkeypatch.setattr(service.ProviderService, "complete_chat", staticmethod(complete))
    credential = SimpleNamespace(metadata_json={"accountId": "fixture"})
    monkeypatch.setattr(service, "load_credential", AsyncMock(return_value=credential))
    monkeypatch.setattr(service, "refresh_codex_credential", AsyncMock(return_value={"access": "fixture", "account_id": "fixture"}))
    monkeypatch.setattr(service, "start_attempt", AsyncMock(return_value=None))
    db.add.side_effect = lambda record: AgentRuntime._records.return_value.append(record) if isinstance(record, Message) else None
    url = f"http://127.0.0.1:{unused_tcp_port}/responses"
    if codex:
        monkeypatch.setattr(oauth, "CODEX_RESPONSES_URL", url)
    else:
        settings.models[0].discovery_metadata = {"copilot_api_type": "responses", "copilot_websocket": True}
        monkeypatch.setattr(service, "read_credential", Mock(return_value={"api_key": "fixture"}))
        monkeypatch.setattr(account, "account_api_url", AsyncMock(return_value=url.removesuffix("/responses")))
    requests, connections = [], []
    answer = f"Antwort {SOURCE_CITATION}"
    reasoning = {"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque",
                 "summary": [{"type": "summary_text", "text": "Source selection"}]}
    after_commentary = {"type": "reasoning", "id": "rs_2", "encrypted_content": "opaque-2", "summary": []}
    completed_call = {"type": "function_call", "id": "completed", "call_id": "completed",
                      "name": "web_search", "arguments": '{"query":"test"}'}
    commentary = {"type": "message", "role": "assistant", "phase": "commentary",
                  "content": [{"type": "output_text", "text": "Checking sources."}]}
    output = [reasoning, commentary, completed_call]
    if outcome == "disconnect":
        output.insert(2, after_commentary)
    elif outcome == "terminal_call":
        output = [{**completed_call, "name": "webfetch", "arguments": '{"url":"https://example.com"}'}, reasoning]
    elif outcome == "interleaved_calls":
        output = [completed_call, reasoning, {**completed_call, "id": "second", "call_id": "second",
                                             "arguments": '{"query":"other"}'}]
    elif outcome in ("split_commentary", "partial_commentary"):
        output = [{**commentary, "content": [{"type": "output_text", "text": "Check"},
                                             {"type": "output_text", "text": "ing "}]},
                  {**commentary, "content": [{"type": "output_text", "text": "sources."}]}, completed_call]

    async def serve(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for frame in socket:
            requests.append(json.loads(frame.data))
            connections.append(request.transport)
            if len(requests) <= 2:
                if len(requests) == 1:
                    if codex:
                        await socket.send_json({"type": "response.metadata", "headers": {"X-Codex-Turn-State": "fixture-turn-state"}})
                    if outcome == "terminal_call":
                        await socket.send_json({"type": "response.completed", "response": {"id": "response-1", "output": output}})
                        continue
                    indices = range(len(output))
                    for index in reversed(indices) if outcome == "interleaved_calls" else indices:
                        item = output[index]
                        for part in item.get("content", []):
                            if outcome == "partial_commentary" and index > 0:
                                break
                            await socket.send_json({"type": "response.output_text.delta", "delta": part["text"]})
                        await socket.send_json({"type": "response.output_item.done", "item": item, "output_index": index})
                elif outcome in {"disconnect", "incomplete", "unclassified_after_tool"}:
                    call = {**completed_call, "id": "abandoned", "call_id": "abandoned"}
                    await socket.send_json({"type": "response.output_item.done", "item": call})
                if len(requests) == 2:
                    kind = "output_text" if outcome == "visible_disconnect" else "reasoning_summary_text"
                    await socket.send_json({"type": f"response.{kind}.delta", "delta": "Interrupted draft"})
                    if outcome == "incomplete":
                        await socket.send_json({"type": "response.incomplete", "response": {"status": "incomplete"}})
                    elif outcome.startswith("unclassified"):
                        await socket.send_json({"type": "error", "error": {"code": "upstream_capacity_changed"}})
                    await socket.close()
                    break
            elif outcome == "unclassified_repeated":
                await socket.send_json({"type": "response.created"})
                await socket.send_json({"type": "response.failed", "response": {"error": {"code": "upstream_capacity_changed"}}})
            else:
                await socket.send_json({"type": "response.output_text.delta", "delta": answer})
            await socket.send_json({"type": "response.completed", "response": {"id": "response-1"}})
        return socket

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        abort = {"incomplete": 2, "unclassified_repeated": 3, "unclassified_after_tool": 2, "visible_disconnect": 2}.get(outcome)
        if abort:
            with pytest.raises(ProviderError) as error:
                await AgentRuntime._execute_loop(db, run)
            assert error.value.public_code == {
                "incomplete": "provider.invalidResponse", "visible_disconnect": "provider.connectionInterrupted",
            }.get(outcome, "provider.requestFailed")
        else:
            await AgentRuntime._execute_loop(db, run)
    finally:
        await codex_socket.close_idle()
        await runner.cleanup()
    expected_ids = ["completed", "second"] if outcome == "interleaved_calls" else ["completed"]
    assert [msg.tool_call_id for msg in _tool_messages(db)] == expected_ids
    assert tool_registry._execute_definition.await_count == len(expected_ids)
    completed = [c.kwargs["payload"] for c in timeline.call_args_list if c.args[1] == "tool.completed"]
    assert sorted((c["functionCallIndex"], c["argumentDisposition"]) for c in completed) == [
        (i, "unchanged") for i in range(1, len(expected_ids) + 1)
    ]
    if abort:
        assert len(requests) == abort
        return
    assert len(requests) == 3 and connections[0] is connections[1] and connections[1] is not connections[2]
    assert requests[1]["previous_response_id"] == "response-1" and "previous_response_id" not in requests[2]
    routing = {"x-codex-turn-state": "fixture-turn-state"} if codex else None
    assert [body.get("client_metadata") for body in requests] == [None, routing, routing]
    replay = _responses_replay_items(output)
    for item in replay:
        if item.get("type") == "reasoning" and pseudonymization:
            item["summary"] = []
        if item.get("type") == "function_call":
            item["arguments"] = json.dumps(json.loads(item["arguments"]))
    assert requests[2]["input"] == requests[0]["input"] + replay + requests[1]["input"]
    assert any(event.get("providerAttempt") == 2 and event.get("modelRequest") == 2 for event in events)
    expected_text = [answer] if outcome in ("interleaved_calls", "terminal_call") else ["Checking sources.", answer]
    assert [msg.content for msg in _assistant_messages(db) if msg.content] == expected_text
    recorded = [call for call in timeline.call_args_list if call.args[1].startswith("model.transport")]
    assert [(c.args[1], c.kwargs["run_id"], c.kwargs["correlation_id"], c.kwargs["payload"]["attempt"]) for c in recorded] == [
        ("model.transportCompleted", run.id, "model:1", 1),
        ("model.transportFailed", run.id, "model:2", 1), ("model.transportRecovered", run.id, "model:2", 2),
    ]
    failure = recorded[1].kwargs["payload"].copy()
    assert failure.pop("replayEncodingChanged") is True
    assert recorded[2].kwargs["payload"]["continuationBlockedBy"] == "retryWithoutConnection"
    recovered = next(c.kwargs["payload"]["cache"] for c in timeline.call_args_list
                     if c.args[1] == "model.completed" and c.kwargs["correlation_id"] == "model:2")
    assert (recovered["comparison"], recovered["transport"]["attempt"], recovered["transport"]["inputMode"]) == ("append", 2, "full")
    assert failure.pop("elapsedMs") >= 0
    if outcome == "unclassified":
        assert (failure["providerEvent"], failure["providerErrorCode"], failure["retryReason"]) == (
            "error", "upstream_capacity_changed", "unclassifiedSocketError",
        )
        return
    assert failure == {"attempt": 1, "transport": "websocket", "stage": "receive", "reused": True, "inputMode": "delta",
                       "receivedEvent": True, "closeCode": 1000, "exceptionClass": "ConnectionError",
                       "errorCode": "provider.connectionInterrupted", "responseStarted": True,
                       "retryDecision": "retry", "retryReason": "transientError"}


@pytest.mark.usefixtures("skip_provider_backoff")
@pytest.mark.parametrize("sse,code,total,turn_state", [
    ('data: {"type":"response.output_item.added","item":{"type":"function_call"}}\n\n', "provider.connectionInterrupted", 4, None),
    ("data: {\n\n", "provider.invalidResponse", 2, None),
    ('data: {"type":"error","error":{"type":"invalid_request_error"}}\n\n', "provider.requestFailed", 2, None),
    ("data: {\n\n", "provider.invalidResponse", 2, "fixture-turn-state"),
])
async def test_rejected_socket_charges_http_to_same_budget(monkeypatch, unused_tcp_port, sse, code, total, turn_state):
    from sqlalchemy.ext.asyncio import AsyncSession

    from mato_loop_backend.providers import service
    from mato_loop_backend.providers.base import ProviderTurnState
    from mato_loop_backend.providers.codex import oauth
    from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig

    methods = []
    recorded = []
    websocket_body = {}
    fallback = []

    async def serve(request):
        methods.append(request.method)
        if request.method == "GET":
            if turn_state is None:
                return web.Response(status=200)
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            websocket_body.update(await socket.receive_json())
            await socket.send_json({"type": "codex.rate_limits", "rate_limits": {}})
            await socket.send_json({"type": "response.metadata", "headers": {}})
            await socket.send_json({"type": "codex.response.metadata", "headers": {"X-Codex-Turn-State": turn_state}})
            await socket.send_json({"type": "error", "error": {"code": "previous_response_not_found"}})
            await socket.close()
            return socket
        if turn_state is not None:
            fallback.append((request.headers.get("x-codex-turn-state"), await request.json()))
        return web.Response(text=sse, content_type="text/event-stream")

    app = web.Application()
    app.router.add_route("*", "/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    monkeypatch.setattr(oauth, "CODEX_RESPONSES_URL", f"http://127.0.0.1:{unused_tcp_port}/responses")
    monkeypatch.setattr(service, "refresh_codex_credential", AsyncMock(return_value={"access": "fixture", "account_id": "fixture"}))
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", credential_id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value.user_id = None
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        with pytest.raises(ProviderError) as error:
            await service.ProviderService.complete(db, provider=provider, safety_reserve_tokens=4096,
                on_transport_event=lambda event, data: recorded.append((event, data)),
                model=ModelConfig(provider_id=provider.id, model_id="openai-codex/gpt-6.1-terra"),
                messages=[{"role": "user", "content": "fixture"}], tools=[], turn_state=ProviderTurnState(), prompt_cache_key="fixture")
        assert (error.value.public_code, methods) == (code, ["GET", *["POST"] * (total - 1)])
        assert [(event, data["attempt"], data["transport"], data["stage"], data.get("statusCode")) for event, data in recorded] == [
            ("model.transportFailed", 1, "websocket", "receive", None) if turn_state
            else ("model.transportFailed", 1, "websocket", "connect", 200),
            *[("model.transportFailed", i, "http", "receive", 200) for i in range(2, total + 1)],
        ]
        assert all(data["receivedEvent"] for _, data in recorded[1:])
        if turn_state is not None:
            assert fallback == [(turn_state, {k: v for k, v in websocket_body.items() if k != "type"})]
    finally:
        await runner.cleanup()


async def test_delta_after_final_answer_and_full_after_history_removal(unused_tcp_port):
    sent = []
    connections = []
    received_limits = []

    async def receive_limits(event):
        received_limits.append(event)

    limits = {"type": "codex.rate_limits", "rate_limits": {"primary": {"used_percent": 25}}}
    answer = {
        "type": "message",
        "role": "assistant",
        "phase": "final_answer",
        "content": [{"type": "output_text", "text": "OK"}],
    }

    async def serve(request):
        connections.append(request.transport)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for frame in socket:
            sent.append(json.loads(frame.data))
            await socket.send_json(limits)
            await socket.send_json({"type": "response.output_item.done", "item": answer})
            response = {"id": "r"}
            if len(sent) == 6:
                response["output"] = [answer, {"type": "reasoning", "encrypted_content": "opaque"}]
            await socket.send_json({"type": "response.completed", "response": response})
        return socket

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        old = [{"role": "user", "content": "then-visible evidence"}]
        latest = [{"role": "user", "content": "next"}]
        after_answer = old + _responses_replay_items([answer])
        edited = latest + _responses_replay_items([{**answer, "content": [{"type": "output_text", "text": "changed"}]}])
        for index, (history, tier) in enumerate((
            (old, None), (after_answer + latest, None),
            (after_answer + latest + _responses_replay_items([answer]), None),
            (after_answer + latest + _responses_replay_items([answer]) * 2, "priority"),
            (latest, "priority"), (edited, "priority"),
        )):
            diagnostic = {}
            stream = codex_socket.events(
                url=f"http://127.0.0.1:{unused_tcp_port}/responses",
                headers={"x-codex-turn-state": "previous-turn"} if index == 0 else {},
                scope={},
                body={"input": history, "service_tier": tier, "client_metadata": {"request": str(index)}},
                timeout=5,
                replay=_responses_replay_items,
                on_rate_limits=receive_limits,
                diagnostic=diagnostic,
            )
            assert [event["type"] async for event in stream] == ["response.output_item.done", "response.completed"]
        assert diagnostic["checkpointBlockedBy"] == "outputViewsDiffer"
        assert (diagnostic["continuationBlockedBy"], diagnostic["outputDifference"]) == (
            "outputChanged", {"position": 1, "previousItemKind": "assistant", "currentItemKind": "assistant",
                              "changedFields": ["content"]},
        )
        assert received_limits == [limits] * 6
        assert [(body.get("previous_response_id"), body["input"]) for body in sent] == [
            (None, old),
            ("r", latest),
            ("r", []),
            (None, after_answer + latest + _responses_replay_items([answer]) * 2),
            (None, latest),
            (None, edited),
        ]
        assert [body["client_metadata"] for body in sent] == [
            {"request": "0", "x-codex-turn-state": "previous-turn"},
            *({"request": str(index)} for index in range(1, 6)),
        ]
        assert len(connections) == 1
    finally:
        await codex_socket.close_idle()
        await runner.cleanup()


def test_output_difference_identifies_only_changed_call_fields():
    tools = [{"name": "fixture", "parameters": {"properties": {"patchText": {}, "_reason": {}, "extra": {}}}}]
    call = {"type": "function_call", "name": "fixture", "call_id": "first",
            "arguments": '{"private":1,"_reason":"old","patchText":"original"}'}
    output = [call, {"type": "reasoning", "encrypted_content": "opaque"}, {**call, "call_id": "second"}]
    replay = [{**call, "arguments": '{"patchText":"original", "_reason":"old", "private":1}'}, output[1],
              {**output[2], "arguments": '{"patchText":"protected","extra":2}'}]
    channel = codex_socket.Channel(
        client=Mock(), ws=Mock(), invariant=b"", prefix=[codex_socket._digest(item) for item in output],
        output=[codex_socket._checkpoint_item(item) for item in output], response_id="r", opened_at=0,
    )
    diagnostic = {}
    blocker = channel.continuation_blocker(b"", [codex_socket._digest(item) for item in replay], replay, diagnostic, tools=tools)

    def messages(text):
        second = {"id": "second", "name": "fixture", "arguments": {"patchText": text, "extra": 2}}
        return [{"role": "assistant", "tool_calls": [call, second]}]

    cache_diagnostics.note_argument_preparation(diagnostic["outputDifference"], messages("original"), messages("protected"))
    assert (blocker, diagnostic) == ("outputChanged", {"outputDifference": {
        "position": 3, "previousItemKind": "function_call", "currentItemKind": "function_call",
        "functionCallIndex": 2, "changedFields": ["arguments"],
        "toolName": "fixture", "argumentChanges": {"patchText": "changed", "_reason": "removed", "extra": "added"},
        "omittedArgumentCount": 1, "providerPreparationChanged": ["patchText"],
    }})


async def test_active_stream_can_outlast_receive_timeout(monkeypatch):
    async def receive():
        await asyncio.sleep(0.1)
        return SimpleNamespace(type=codex_socket.aiohttp.WSMsgType.TEXT, data=json.dumps(next(events)))

    events = iter([{"type": "response.output_text.delta", "delta": "a"}] * 4 + [{"type": "response.completed"}])
    client = AsyncMock()
    client.ws_connect.return_value.receive.side_effect = receive
    monkeypatch.setattr(codex_socket.aiohttp, "ClientSession", Mock(return_value=client))
    stream = codex_socket.events(url="https://test.invalid/responses", headers={}, scope={},
                                 body={"input": []}, timeout=0.4, replay=_responses_replay_items)
    assert [event["type"] async for event in stream][-1] == "response.completed"


@pytest.mark.parametrize("reason", ["idleClosed", "idleTimeout", "idleUnexpectedFrame", "streamCancelled"])
async def test_socket_loss_does_not_consume_a_model_attempt(unused_tcp_port, monkeypatch, reason):
    close_first = asyncio.Event()
    first_closed = asyncio.Event()
    sent = []

    async def serve(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        sent.append(await socket.receive_json())
        if len(sent) == 1 and reason == "streamCancelled":
            await socket.send_json({"type": "response.created"})
        else:
            await socket.send_json({"type": "response.completed", "response": {"id": "r"}})
        if len(sent) == 1:
            await close_first.wait()
            if reason == "idleClosed":
                await socket.close(code=1001)
            else:
                if reason == "idleUnexpectedFrame":
                    await socket.send_json({"type": "unexpected"})
                await socket.receive()
            first_closed.set()
        else:
            await socket.receive()
        return socket

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "localhost", unused_tcp_port).start()
        history = [{"role": "user", "content": "fixture"}]
        options = dict(url=f"http://localhost:{unused_tcp_port}/responses", headers={}, scope={},
                       body={"input": history}, timeout=2, replay=_responses_replay_items)
        with monkeypatch.context() as patch:
            if reason == "idleTimeout":
                patch.setattr(codex_socket, "IDLE_TIMEOUT_SECONDS", 0)
            stream = codex_socket.events(**options)
            if reason == "streamCancelled":
                await anext(stream)
                with pytest.raises(asyncio.CancelledError):
                    await stream.athrow(asyncio.CancelledError())
            else:
                async for _ in stream:
                    pass
        close_first.set()
        await asyncio.wait_for(first_closed.wait(), timeout=2)
        diagnostic = {}
        async for _ in codex_socket.events(**options, diagnostic=diagnostic):
            pass
        assert (diagnostic["continuationBlockedBy"], diagnostic.get("previousCloseCode")) == (
            reason, 1001 if reason == "idleClosed" else None,
        )
        assert [(frame.get("previous_response_id"), frame["input"]) for frame in sent] == [(None, history)] * 2
    finally:
        close_first.set()
        await codex_socket.close_idle()
        await runner.cleanup()


@pytest.mark.parametrize("adapter_type", ["openai-codex", "github-copilot"])
@pytest.mark.parametrize("outcome", [
    "handshake_rejected", "previous_response_not_found", "lost_after_send", "malformed", "rate_limit_exceeded",
    "context_length_exceeded", "unclassified_delta_rejected", "unclassified_full_rejected", "malformed_error_code",
    "server_is_overloaded", "policy_capacity_unavailable", "slow_down", "duplicate_field", "conflicting_status",
])
async def test_http_retry_requires_unambiguous_rejection(unused_tcp_port, adapter_type, outcome):
    async def serve(request):
        if outcome == "handshake_rejected":
            return web.Response(status=426)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.receive_json()
        if outcome == "unclassified_delta_rejected":
            await socket.send_json({"type": "response.completed", "response": {"id": "r"}})
            await socket.receive_json()
        if outcome == "malformed":
            await socket.send_str("{")
        elif outcome == "duplicate_field":
            await socket.send_str('{"type":"response.completed","response":{"id":"a","id":"b"}}')
        elif outcome == "conflicting_status":
            await socket.send_json({"type": "response.completed", "response": {"id": "r", "status": "incomplete"}})
        elif outcome in {"unclassified_delta_rejected", "unclassified_full_rejected"}:
            await socket.send_json({"type": "error", "error": {"type": "invalid_request_error"}})
        elif outcome == "malformed_error_code":
            await socket.send_json({"type": "error", "error": {"code": {}}})
        elif outcome == "slow_down":
            await socket.send_json({"type": "error", "error": {"code": outcome}, "headers": {"Retry-After": "3"}})
        elif outcome != "lost_after_send":
            await socket.send_json({"type": "error", "error": {"code": outcome}})
        await socket.close()
        return socket

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        options = dict(url=f"http://localhost:{unused_tcp_port}/responses", headers={},
                       scope={"adapterType": adapter_type}, body={"input": []}, timeout=5,
                       replay=_responses_replay_items)
        if outcome == "unclassified_delta_rejected":
            async for _ in codex_socket.events(**options):
                pass
        stream = codex_socket.events(**options)
        if outcome in {"lost_after_send", "malformed", "unclassified_full_rejected", "malformed_error_code",
                       "duplicate_field", "conflicting_status"} or (
            outcome == "unclassified_delta_rejected" and adapter_type == "github-copilot"
        ):
            with pytest.raises(ProviderError) as error:
                await anext(stream)
            assert error.value.public_code == {
                "lost_after_send": "provider.connectionInterrupted",
                "unclassified_full_rejected": "provider.requestFailed",
                "unclassified_delta_rejected": "provider.requestFailed",
            }.get(outcome, "provider.invalidResponse")
        elif outcome in {"rate_limit_exceeded", "context_length_exceeded", "server_is_overloaded", "policy_capacity_unavailable", "slow_down"}:
            with pytest.raises(ProviderError) as error:
                await anext(stream)
            assert (error.value.public_code, error.value.status_code, error.value.retry_after) == {
                "rate_limit_exceeded": ("provider.rateLimited", 429, None),
                "context_length_exceeded": ("agent.contextWindowExceeded", 400, None),
                "server_is_overloaded": ("provider.unavailable", 503, None),
                "policy_capacity_unavailable": ("provider.unavailable", 503, None),
                "slow_down": ("provider.rateLimited", 429, 3.0),
            }[outcome]
        else:
            with pytest.raises(codex_socket.RetryOverHttp):
                await anext(stream)
    finally:
        await codex_socket.close_idle()
        await runner.cleanup()

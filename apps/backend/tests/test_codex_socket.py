import json

import pytest
from aiohttp import web

from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex import socket as codex_socket
from mato_loop_backend.providers.openai_compatible import _responses_replay_items


async def test_delta_after_final_answer_and_full_after_history_removal(unused_tcp_port):
    sent = []
    connections = []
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
            await socket.send_json(
                {"type": "response.completed", "response": {"id": "r", "output": [answer]}}
            )
        return socket

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        old = [{"role": "user", "content": "then-visible evidence"}]
        latest = [{"role": "user", "content": "next"}]
        for history in (old, old + _responses_replay_items([answer]) + latest, latest):
            stream = codex_socket.events(
                url=f"http://127.0.0.1:{unused_tcp_port}/responses",
                headers={},
                scope={},
                body={"input": history},
                timeout=5,
                replay=_responses_replay_items,
                fallback=None,
            )
            assert [event["type"] async for event in stream] == ["response.completed"]
        assert [(body.get("previous_response_id"), body["input"]) for body in sent] == [
            (None, old),
            ("r", latest),
            (None, latest),
        ]
        assert len(connections) == 1
    finally:
        await codex_socket.close_idle()
        await runner.cleanup()


@pytest.mark.parametrize("outcome", ["handshake_rejected", "previous_response_not_found", "lost_after_send", "rate_limit_exceeded", "context_length_exceeded"])
async def test_http_retry_requires_unambiguous_rejection(unused_tcp_port, outcome):
    async def serve(request):
        if outcome == "handshake_rejected":
            return web.Response(status=426)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.receive_json()
        if outcome != "lost_after_send":
            await socket.send_json({"type": "error", "error": {"code": outcome}})
        await socket.close()
        return socket

    async def fallback():
        yield {"via": "http"}

    app = web.Application()
    app.router.add_get("/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        stream = codex_socket.events(
            url=f"http://127.0.0.1:{unused_tcp_port}/responses", headers={}, scope={}, body={"input": []},
            timeout=5, replay=_responses_replay_items, fallback=fallback,
        )
        if outcome == "lost_after_send":
            with pytest.raises(ProviderError, match="interrupted"):
                await anext(stream)
        elif outcome in {"rate_limit_exceeded", "context_length_exceeded"}:
            with pytest.raises(ProviderError) as error:
                await anext(stream)
            assert (error.value.public_code, error.value.status_code) == (
                ("provider.rateLimited", 429) if outcome == "rate_limit_exceeded" else ("agent.contextWindowExceeded", 400)
            )
        else:
            assert [event async for event in stream] == [{"via": "http"}]
    finally:
        await runner.cleanup()

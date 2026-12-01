import importlib.util
import json
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from mato_loop_backend.providers.realtime.transport import RealtimeEndpoint

spec = importlib.util.spec_from_file_location(
    "voice_latency_eval", Path(__file__).resolve().parents[3] / "scripts/voice-latency-eval.py",
)
evaluation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluation)


async def test_direct_voice_trial_simulates_tool_without_execution():
    class Socket:
        def __init__(self):
            self.sent = []
            self.events = iter([
                {"type": "session.created"},
                {"type": "session.updated"},
                {"type": "response.output_audio.delta"},
                {"type": "response.output_item.done", "item": {
                    "type": "function_call", "status": "completed", "call_id": "call-1",
                    "name": "agent_task", "arguments": '{"action":"delegate","instruction":"test"}',
                }},
                {"type": "response.done", "response": {"status": "completed", "output": []}},
                {"type": "response.output_audio.delta"},
                {"type": "response.done", "response": {"status": "completed", "output": []}},
            ])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def receive_json(self):
            return next(self.events)

        async def send_json(self, event):
            self.sent.append(event)

    socket = Socket()

    class Client:
        def ws_connect(self, *_args, **_kwargs):
            return socket

    result = await evaluation.trial(
        Client(), "model", "voice", RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        "key", "direct", "task", "Synthetic task", evaluation.HISTORY,
    )
    output = next(event["item"]["output"] for event in socket.sent
                  if event.get("item", {}).get("type") == "function_call_output")
    messages = [event["item"]["content"][0]["text"] for event in socket.sent
                if event.get("item", {}).get("type") == "message"]
    assert (result["delegated"], result["firstAudioMs"] is not None, json.loads(output)["status"], messages) == (
        True, True, "running",
        ["[Prior conversation data, not a new task. Do not answer it again.]\n"
         + json.dumps(evaluation.HISTORY, ensure_ascii=False), "Synthetic task"],
    )


async def test_voice_evaluation_rejects_redirects():
    received = []
    app = web.Application()

    async def redirect(_request):
        raise web.HTTPFound("/target")

    async def target(_request):
        received.append(True)
        return web.Response()

    app.router.add_get("/redirect", redirect)
    app.router.add_get("/target", target)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]
        async with aiohttp.ClientSession(trace_configs=[evaluation.no_redirect_trace()]) as client:
            with pytest.raises(evaluation.EvaluationError):
                await client.get(f"http://127.0.0.1:{port}/redirect")
        assert not received
    finally:
        await runner.cleanup()

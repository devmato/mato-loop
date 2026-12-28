import asyncio
import json
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.realtime import live


def frame(event):
    return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(event), "")


STARTED = frame({"type": "session.started", "session": {"id": "live_test", "status": "active"}})
CLOSED = frame({"type": "session.closed", "usage": {"seconds": 16}, "reason": "close_requested"})


@pytest.fixture
def transport():
    with patch.object(live.aiohttp, "ClientSession") as factory:
        client = factory.return_value
        client.__aenter__.return_value = client
        ws = client.ws_connect.return_value
        ws.__aenter__.return_value = ws
        ws.closed = False
        ws.send_str = AsyncMock()
        ws.receive = AsyncMock()
        yield factory, client, ws


async def connect():
    return await live.LiveSocket.connect(
        api_key="fixture",
        model="gpt-live-1.2",
        voice="nuri",
        instructions="Delegate lookups.",
    )


async def test_live_primary_stream_and_final_usage(transport):
    factory, client, ws = transport
    delegation = {"type": "session.delegation.created", "delegation": {"id": "del_1"}}
    ws.receive.side_effect = [
        STARTED,
        frame(delegation),
        frame({"type": "session.usage.updated", "usage": {"seconds": 12}}),
        frame({"type": "session.commentary.appended", "client_event_id": "evt_1"}),
        CLOSED,
    ]
    socket = await connect()
    request = client.ws_connect.call_args
    assert request.args == ("wss://api.openai.com/v1/live/sessions",)
    assert request.kwargs["headers"] == {"Authorization": "Bearer fixture"}
    trace = factory.call_args.kwargs["trace_configs"][0]
    with pytest.raises(ProviderError):
        await trace.on_request_redirect[0](None, None, None)

    await socket.send_pcm(b"\x01\x00\xff\xff")
    assert await socket.receive() == delegation
    result = {
        "type": "session.commentary.append",
        "event_id": "evt_1",
        "delegation_id": "del_1",
        "content": "Lookup complete.",
    }
    await socket.send(result)
    await socket.receive()
    assert socket.usage_seconds == 12 and not socket.finalized
    await socket.close()
    await socket.close()
    assert socket.usage_seconds == 16 and socket.finalized
    assert [json.loads(call.args[0]) for call in ws.send_str.await_args_list] == [
        {
            "type": "session.start",
            "session": {
                "model": "gpt-live-1.2",
                "instructions": "Delegate lookups.",
                "audio": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "output": {"voice": "nuri"},
                },
                "delegation": {"type": "client"},
                "store": False,
            },
        },
        {"type": "session.input_audio.append", "audio": "AQD//w=="},
        result,
        {"type": "session.close"},
    ]
    ws.__aexit__.assert_awaited_once()
    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (frame({"type": "error", "error": {"message": "sensitive"}}), "provider.requestFailed"),
        (frame({"type": "session.created"}), "provider.invalidResponse"),
        (
            frame({
                "type": "session.started",
                "session": {"id": "s", "delegation": {"type": "responses"}},
            }),
            "provider.invalidResponse",
        ),
        (aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, "sensitive", ""), "provider.invalidResponse"),
        (TimeoutError("sensitive"), "provider.timeout"),
    ],
)
async def test_startup_fails_closed_without_provider_details(transport, message, code, caplog):
    _, client, ws = transport
    ws.receive.side_effect = [message]
    with pytest.raises(ProviderError) as caught:
        await connect()
    assert caught.value.public_code == code
    assert "sensitive" not in str(caught.value) + caplog.text
    ws.__aexit__.assert_awaited_once()
    client.__aexit__.assert_awaited_once()


async def test_bounded_write_and_incomplete_finalization(transport, monkeypatch):
    _, client, ws = transport
    ws.receive.side_effect = [STARTED]
    socket = await connect()
    with pytest.raises(ProviderError):
        await socket.send_pcm(b"\x01")
    with pytest.raises(ProviderError):
        await socket.send({"type": "response.create"})
    ws.send_str.assert_awaited_once()

    async def stalled(_data):
        await asyncio.Event().wait()

    ws.send_str.side_effect = stalled
    monkeypatch.setattr(live, "_WRITE_TIMEOUT", 0.01)
    with pytest.raises(ProviderError) as caught:
        await socket.send({"type": "session.input_audio.mute"})
    assert caught.value.public_code == "provider.timeout"
    await socket.close()
    assert not socket.finalized and socket.usage_seconds is None
    client.__aexit__.assert_awaited_once()

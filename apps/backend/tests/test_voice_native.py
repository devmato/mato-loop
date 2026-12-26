import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from mato_loop_backend.providers.base import ProviderMediaInput, ProviderResult
from mato_loop_backend.providers.realtime import transport
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelConfig,
    ModelInputModality,
)
from mato_loop_backend.voice import controller, native, questions


def test_native_sdp_keeps_the_browser_media_only():
    audio = 'v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111 63\r\na=mid:0\r\n'
    assert transport.audio_only(audio)
    for channel in ('m=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'm=application 0 data', 'a=sctp-port:5000'):
        assert not transport.audio_only(audio + channel + '\r\n')


async def start_route(text='Hallo', **kwargs):
    router, send = native.RealtimeRouter(), AsyncMock()
    await router.request(send, "vad", text, history=[], pseudonymize=False, **kwargs)
    request = send.await_args.args[0]
    response = {"id": "route", "metadata": request["response"]["metadata"]}
    assert router.consume({"type": "response.created", "response": response})
    return router, request, response


def done(response, name, arguments):
    call = {"id": "item_1", "type": "function_call", "call_id": "call_1", "name": name, "arguments": arguments}
    return {"type": "response.done", "response": {**response, "status": "completed", "output": [call]}}


async def test_native_reply_uses_the_audio_item_and_only_its_matching_final_transcript():
    router, request, response = await start_route()
    body = request["response"]
    assert 'input' not in body and body['conversation'] == 'auto' and body['output_modalities'] == ['audio']
    assert body['tool_choice'] == 'auto'
    assert [tool["name"] for tool in body["tools"]] == list(controller.VOICE_TOOLS)
    event = done(response, 'respond', json.dumps({"action": "reply", "reply": "Wie geht's dir?"}))
    item = {"type": "response.output_item.done", "item": event["response"]["output"][0]}
    assert not router.consume({**item, "response_id": "playback"})
    assert router.consume({**item, "response_id": "route"})
    assert router.take("vad", "Hallo") is None
    assert router.consume(event)
    assert router.take("vad", "Andere Worte") is None
    assert router.take("vad", "Hallo") == controller.Respond(action='reply', reply="Wie geht's dir?")
    assert router.take("vad", "Hallo") is None


async def test_realtime_can_propose_a_title_but_not_an_id_or_command():
    text = 'Öffne Urlaub im Projekt Reisen'
    router, _, response = await start_route(text)
    assert router.consume(done(response, 'session_switch', '{"target":"current","title":"Urlaub","project":"Reisen"}'))
    assert router.take('vad', text) == controller.Switch(target='current', title='Urlaub', project='Reisen')


async def test_realtime_survey_offers_only_the_supplied_response_schema():
    router, request, response = await start_route(schema=questions.Turn, instructions=questions.INSTRUCTIONS)
    assert request['response']['conversation'] == 'none' and request['response']['input'][-1]['id'] == 'vad'
    assert request['response']['output_modalities'] == ['text'] and request['response']['tool_choice'] == 'required'
    tool, = request['response']['tools']
    assert tool['name'] == 'respond'
    assert set(tool['parameters']['properties']) == set(questions.Turn.model_fields)
    assert not router.consume({'type': 'response.output_item.added', 'response_id': 'route',
                               'item': {'type': 'function_call', 'name': 'session_send'}})
    assert router.consume(done(response, 'respond', '{"action":"show","question":1}'))
    assert router.take('vad', 'Hallo') == questions.Turn(action='show', question=1)


async def test_native_tool_output_is_scoped_to_one_chat_and_one_turn():
    session, turn = uuid4(), uuid4()
    text = 'Was ist das Ergebnis?'
    router, _, response = await start_route(text, turn_id=turn)
    assert router.consume(done(response, 'session_read', '{"target":"current","view":"result"}'))
    assert router.take('vad', text, session_id=session, turn_id=uuid4()) is None
    assert router.take('vad', text, session_id=session, turn_id=turn) == controller.Read(target='current', view='result')
    assert router.followup(uuid4(), turn, 'Private Antwort') is None
    assert router.followup(session, uuid4(), 'Andere Antwort') is None
    event = router.followup(session, turn, 'Es ist fertig.')
    assert event['type'] == 'conversation.item.create' and event['item']['call_id'] == 'call_1'
    assert router.followup(session, turn, 'Erneut') is None


async def test_send_discards_sensitive_cue_and_does_not_restart_the_turn():
    router, _, response = await start_route()
    assert router.consume(done(response, 'session_send', '{"target":"current","cue":"Dein Passwort ist privat."}'))
    duplicate = AsyncMock()
    await router.request(duplicate, "vad", "Hallo", history=[], pseudonymize=False)
    duplicate.assert_not_awaited()
    assert router.take("vad", "Hallo") == controller.Send(target='current')


@pytest.mark.parametrize('name,arguments', [
    ('session_send', '{"target":"current","transcript":"Anderer Auftrag"}'),
    ('session_send', '{"target":"referenced","target":"current"}'),
    ('respond', '{"action":"approve","reply":""}'),
    ('session_switch', '{"target":"current","sessionId":"other"}'),
    ('respond', '{"action":"reply","reply":"Wie lautet dein Passwort?"}'),
])
async def test_unsafe_route_never_speaks_or_dispatches_model_text(name, arguments):
    router, _, response = await start_route()
    assert router.consume(done(response, name, arguments))
    decision = router.take("vad", "Hallo")
    assert decision.action == "reply" and decision.reply not in arguments


@pytest.mark.parametrize('second', ['{"target":"referenced"}', 'invalid'])
async def test_realtime_never_dispatches_a_partial_or_conflicting_batch(second):
    router, _, response = await start_route()
    event = done(response, 'session_send', '{"target":"current"}')
    output = event['response']['output']
    output.append({**output[0], 'arguments': second})
    assert router.consume(event)
    assert router.take('vad', 'Hallo').action == 'reply'


@pytest.mark.parametrize("timeout", [True, False])
async def test_unsupported_sideband_blocks_current_late_and_subsequent_work(timeout):
    router, request, response = await start_route()
    if timeout:
        assert router.expire()
    else:
        assert router.consume({"type": "error", "error": {"event_id": request["event_id"]}})
    assert router.consume(done(response, 'session_send', '{"target":"current"}'))
    assert router.take("vad", "Hallo").action == "reply"
    assert router.take("next", "Hallo").action == "reply"
    following = AsyncMock()
    await router.request(following, "next", "Hallo", history=[], pseudonymize=False)
    following.assert_not_awaited()


async def test_internal_audio_enriches_one_conversation_call_with_original_asr(monkeypatch):
    provider = LlmProviderConfig(name="Voice", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    target = dict(wav=b"test", history=[], model=model, provider=provider, pseudonymize=False,
                  reasoning_effort=None, session_id=uuid4(), user_id=uuid4())
    complete = AsyncMock(return_value=ProviderResult(content='Hallo!'))
    monkeypatch.setattr(ProviderService, "complete", complete)
    await controller.converse(None, text='Moin!', **target)
    assert complete.await_args.kwargs['media_inputs'] is None
    complete.reset_mock()
    model.input_modalities.add(ModelInputModality.AUDIO)
    reply = await controller.converse(None, text='Moin!', **target)
    assert reply == controller.Respond(action='reply', reply='Hallo!')
    complete.assert_awaited_once()
    request = complete.await_args.kwargs
    send = next(tool for tool in request['tools'] if tool['name'] == 'session_send')
    assert 'transcript' not in send['parameters']['properties']
    assert json.loads(request['messages'][-1]['content'])['utterance'] == 'Moin!'
    assert request["media_inputs"] == [ProviderMediaInput(1, b"test", "audio/wav", "audio")]
    assert request["pseudonymization_enabled"] and request["tool_choice"] == "auto"

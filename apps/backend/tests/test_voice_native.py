import json
from types import SimpleNamespace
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
from mato_loop_backend.voice import controller, native, outcome, questions


def test_native_sdp_keeps_the_browser_media_only():
    audio = 'v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111 63\r\na=mid:0\r\n'
    assert transport.audio_only(audio)
    for channel in ('m=application 9 UDP/DTLS/SCTP webrtc-datachannel', 'm=application 0 data', 'a=sctp-port:5000'):
        assert not transport.audio_only(audio + channel + '\r\n')


async def start_route(text='Hallo', **kwargs):
    router, send = native.RealtimeRouter(), AsyncMock()
    await router.request(send, "vad", text, snapshot=controller.conversation_input([], None), pseudonymize=False, **kwargs)
    request = send.await_args.args[0]
    response = {"id": "route", "metadata": request["response"]["metadata"]}
    assert router.consume({"type": "response.created", "response": response})
    return router, request, response


def done(response, name, arguments):
    call = {"id": "item_1", "type": "function_call", "call_id": "call_1", "name": name, "arguments": arguments}
    return {"type": "response.done", "response": {**response, "status": "completed", "output": [call]}}


def speech(phase, text):
    return {'id': phase, 'type': 'message', 'role': 'assistant', 'status': 'completed', 'phase': phase,
            'content': [{'type': 'output_audio', 'transcript': text}]}


async def test_native_reply_uses_the_audio_item_and_only_its_matching_final_transcript():
    router, request, response = await start_route()
    body = request["response"]
    assert 'input' not in body and body['conversation'] == 'auto' and body['output_modalities'] == ['audio']
    assert body['tool_choice'] == 'auto'
    assert [tool["name"] for tool in body["tools"]] == list(controller.VOICE_TOOLS)
    event = done(response, 'respond', json.dumps({'action': 'pause'}))
    item = {"type": "response.output_item.done", "item": event["response"]["output"][0]}
    assert not router.consume({**item, "response_id": "playback"})
    assert router.consume({**item, "response_id": "route"})
    assert router.take("vad", "Hallo") is None
    assert router.consume(event)
    assert router.take("vad", "Andere Worte") is None
    assert router.take("vad", "Hallo") == controller.Respond(action='pause')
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
    text = 'Was ist der Status?'
    router, request, response = await start_route(text, turn_id=turn)
    router.session_id = session
    event = done(response, 'session_read', '{"target":"current"}')
    event['response']['output'].insert(0, speech('commentary', 'Ich schaue nach.'))
    assert router.consume(event)
    assert router.take('vad', text, session_id=session, turn_id=uuid4()) is None
    tool = router.take('vad', text, session_id=session, turn_id=turn)
    assert tool == controller.Read(target='current', view='status')
    assert router.snapshot.output(tool, outcome('status', result={'status': 'completed'}))
    live = SimpleNamespace(session_id=uuid4(), turn=SimpleNamespace(id=turn), turns={'vad': text},
                           user_speaking=False, pseudonymize=False, send=AsyncMock(), begin_playback=lambda *_: SimpleNamespace())
    assert not await router.resume(live, 'vad', live.turn, text)
    live.session_id = session
    assert not await router.resume(live, 'vad', SimpleNamespace(id=uuid4()), text)
    assert await router.resume(live, 'vad', live.turn, text)
    event = live.send.await_args_list[0].args[0]
    assert event['type'] == 'conversation.item.create' and event['item']['call_id'] == 'call_1'
    assert len(event['item']['id']) <= 32
    assert json.loads(event['item']['output'])['availableTools'] == list(controller.LOOKUPS)
    follow = live.send.await_args.args[0]['response']
    assert follow['tools'] == request['response']['tools']
    assert router.consume({'type': 'response.created', 'response': {'id': 'next', 'metadata': follow['metadata']}})
    assert not router.consume({'type': 'response.output_item.added', 'response_id': 'next',
                               'item': {'type': 'function_call', 'name': 'session_send'}})
    assert not await router.resume(live, 'vad', live.turn, text)


@pytest.mark.parametrize('cue', ['Dein Passwort ist privat.', 'Zu lang. ' * 60])
async def test_send_discards_unusable_cue_and_does_not_restart_the_turn(cue):
    router, _, response = await start_route()
    assert router.consume(done(response, 'session_send', json.dumps({'target': 'current', 'cue': cue})))
    duplicate = AsyncMock()
    await router.request(duplicate, "vad", "Hallo", snapshot=router.snapshot, pseudonymize=False)
    duplicate.assert_not_awaited()
    assert router.take("vad", "Hallo") == controller.Send(target='current')


@pytest.mark.parametrize('name,arguments', [
    ('session_send', '{"target":"current","transcript":"Anderer Auftrag"}'),
    ('session_send', '{"target":"referenced","target":"current"}'),
    ('respond', '{"action":"approve","reply":""}'),
    ('session_switch', '{"target":"current","sessionId":"other"}'),
    ('respond', '{"action":"reply","reply":"Wie geht es dir?"}'),
])
async def test_unsafe_route_never_speaks_or_dispatches_model_text(name, arguments):
    router, _, response = await start_route()
    assert router.consume(done(response, name, arguments))
    decision = router.take("vad", "Hallo")
    assert isinstance(decision, controller.Rejected) and decision.reply not in arguments


@pytest.mark.parametrize('second', ['{"target":"referenced"}', 'invalid'])
async def test_realtime_never_dispatches_a_partial_or_conflicting_batch(second):
    router, _, response = await start_route()
    event = done(response, 'session_send', '{"target":"current"}')
    output = event['response']['output']
    output.append({**output[0], 'id': 'item_2', 'call_id': 'call_2', 'arguments': second})
    assert router.consume(event)
    assert isinstance(router.take('vad', 'Hallo'), controller.Rejected)


@pytest.mark.parametrize("timeout", [True, False])
async def test_unsupported_sideband_rejects_only_the_failed_turn(timeout):
    router, send = native.RealtimeRouter(), AsyncMock()
    await router.request(send, 'vad', 'Hallo', snapshot=controller.conversation_input([], None), pseudonymize=False)
    request = send.await_args.args[0]
    response = {'id': 'old', 'metadata': request['response']['metadata']}
    if timeout:
        assert router.expire()
    else:
        assert router.consume({'type': 'response.created', 'response': response})
        assert router.consume({"type": "error", "error": {"event_id": request["event_id"]}})
    assert isinstance(router.take("vad", "Hallo"), controller.Rejected)
    await router.request(send, 'next', 'Hallo', snapshot=controller.conversation_input([], None), pseudonymize=False)
    current = {'id': 'new', 'metadata': send.await_args.args[0]['response']['metadata']}
    assert router.consume({'type': 'response.created', 'response': current})
    if timeout:
        assert await router.discard_late({'type': 'response.created', 'response': response}, send)
        send.assert_awaited_with({'type': 'response.cancel', 'response_id': 'old'})
    assert await router.discard_late(done(response, 'session_send', '{"target":"current"}'), send)
    output = [speech('commentary', 'Einen Moment.'), speech('final_answer', 'Hallo!')]
    assert router.consume({'type': 'response.done', 'response': {**current, 'status': 'completed', 'output': output}})
    assert router.take('next', 'Hallo') == 'Hallo!'


async def test_internal_audio_enriches_one_conversation_call_with_original_asr(monkeypatch):
    provider = LlmProviderConfig(name="Voice", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    target = dict(wav=b"test", snapshot=controller.conversation_input([], None, 'Moin!'), model=model, provider=provider, pseudonymize=False,
                  reasoning_effort=None, session_id=uuid4(), user_id=uuid4())
    complete = AsyncMock(return_value=ProviderResult(content='Hallo!'))
    monkeypatch.setattr(ProviderService, "complete", complete)
    await controller.converse(None, text='Moin!', **target)
    assert complete.await_args.kwargs['media_inputs'] is None
    complete.reset_mock()
    model.input_modalities.add(ModelInputModality.AUDIO)
    reply = await controller.converse(None, text='Moin!', **target)
    assert reply == 'Hallo!'
    complete.assert_awaited_once()
    request = complete.await_args.kwargs
    send = next(tool for tool in request['tools'] if tool['name'] == 'session_send')
    assert 'transcript' not in send['parameters']['properties']
    assert json.loads(request['messages'][-1]['content'])['utterance'] == 'Moin!'
    assert request["media_inputs"] == [ProviderMediaInput(1, b"test", "audio/wav", "audio")]
    assert request["pseudonymization_enabled"] and request["tool_choice"] == "auto"

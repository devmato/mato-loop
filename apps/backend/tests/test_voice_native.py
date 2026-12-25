import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from mato_loop_backend.providers.base import ProviderMediaInput, ProviderResult, ToolCall
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelInputModality,
)
from mato_loop_backend.voice import controller, native, questions


def test_custom_realtime_deployment_requires_explicit_audio_capability():
    provider = LlmProviderConfig(name="Voice", adapter_type="azure-openai-realtime")
    model = ModelConfig(provider_id=provider.id, model_id="gpt-realtime", capabilities={ModelCapability.REALTIME_AUDIO})
    assert native.supports_realtime(model, provider)
    model.model_id = "voice-deployment"
    assert not native.supports_realtime(model, provider)
    model.input_modalities.add(ModelInputModality.AUDIO)
    assert native.supports_realtime(model, provider)


async def start_route(text='Hallo', **kwargs):
    router, send = native.RealtimeRouter(), AsyncMock()
    await router.request(send, "vad", text, history=[], pseudonymize=False, **kwargs)
    request = send.await_args.args[0]
    response = {"id": "route", "metadata": request["response"]["metadata"]}
    assert router.consume({"type": "response.created", "response": response})
    return router, request, response


def done(response, name, arguments):
    call = {"type": "function_call", "name": name, "arguments": arguments}
    return {"type": "response.done", "response": {**response, "status": "completed", "output": [call]}}


async def test_native_reply_uses_the_audio_item_and_only_its_matching_final_transcript():
    router, request, response = await start_route()
    body = request["response"]
    assert body["input"][-1] == {"type": "item_reference", "id": "vad"}
    assert body["conversation"] == "none" and body["output_modalities"] == ["text"]
    assert [tool["name"] for tool in body["tools"]] == [
        'session_send', 'session_read', 'session_switch', 'sessions', 'notifications', 'respond',
    ]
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
    tool, = request['response']['tools']
    assert tool['name'] == 'respond'
    assert set(tool['parameters']['properties']) == set(questions.Turn.model_fields)
    assert not router.consume({'type': 'response.output_item.added', 'response_id': 'route',
                               'item': {'type': 'function_call', 'name': 'session_send'}})
    assert router.consume(done(response, 'respond', '{"action":"show","question":1}'))
    assert router.take('vad', 'Hallo') == questions.Turn(action='show', question=1)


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


async def test_internal_audio_is_transient_and_requires_one_usable_transcript(monkeypatch):
    provider = LlmProviderConfig(name="Voice", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    target = dict(wav=b"test", history=[], model=model, provider=provider, pseudonymize=False,
                  reasoning_effort=None, session_id=uuid4(), user_id=uuid4())
    args = {"action": "reply", "reply": "Hallo!"}
    complete = AsyncMock(return_value=ProviderResult(tool_calls=[ToolCall("a", "respond", args)]))
    monkeypatch.setattr(ProviderService, "complete", complete)
    assert await native.audio_turn(None, **target) is None
    complete.assert_not_awaited()
    model.input_modalities.add(ModelInputModality.AUDIO)
    assert await native.audio_turn(None, **target) is None
    args["transcript"] = "Moin!"
    text, reply = await native.audio_turn(None, **target)
    assert (text, reply.action, reply.reply) == ('Moin!', 'reply', 'Hallo!')
    request = complete.await_args.kwargs
    send = next(tool for tool in request['tools'] if tool['name'] == 'session_send')
    assert 'transcript' in send['parameters']['required']
    assert request["media_inputs"] == [ProviderMediaInput(1, b"test", "audio/wav", "audio")]
    assert request["pseudonymization_enabled"] and request["tool_choice"] == "required"

import asyncio
import json

import pytest
import test_voice

from mato_loop_backend.agent.projection import COMPACTION_HEADINGS
from mato_loop_backend.providers.base import ProviderResult, ToolCall
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.models import ModelDefaultsSettings
from mato_loop_backend.voice import controller, steering
from mato_loop_backend.voice.controller import converse

voice_db = test_voice.voice_db


def summary(goal):
    return '\n'.join(f'## {name}\n{goal if name == "Goal" else "None"}' for name in COMPACTION_HEADINGS)


@pytest.mark.parametrize('native', [False, True])
async def test_long_call_reuses_compaction_but_delegates_only_originals(voice_db, native):
    tree = voice_db
    live, _ = await test_voice.begin(tree, native=native)
    live.result_worker.cancel()
    await asyncio.gather(live.result_worker, return_exceptions=True)
    complete = controller.ProviderService.complete
    first = controller.Dialogue('Eine Reise für maximal 900 Euro.', 'Wohin?')
    correction = controller.Dialogue('Korrektur: nur 600 Euro. Nicht buchen!', 'Nur planen.')
    live.history.extend([first, controller.Dialogue('Mein Passwort ist privat.', 'Nein.'),
                         ('', 'Mitteilung aus einer anderen Session'), controller.Inherited('Früherer Chat', 'Nur planen'),
                         correction, *[controller.Dialogue('Pause', 'Okay') for _ in range(8)]])
    state = live.compaction
    state.trigger = 1
    if native:
        # A working model is configured, but never a fallback for Realtime.
        state.schedule(live, tree.factory)
        await state.task
        complete.assert_not_awaited()
        async with tree.factory() as db:
            defaults = await SettingsStore.load(db, ModelDefaultsSettings)
            defaults.compaction_model_id = tree.decision_model_id
            await SettingsStore.save(db, defaults)
            await db.commit()
        state.retry_at = 0
    live.pseudonymize = True
    complete.return_value = ProviderResult(content=summary('Nur planen, 600 Euro.'))
    state.schedule(live, tree.factory)
    await state.task
    request = complete.await_args.kwargs
    prompt = request['messages'][-1]['content']
    assert first.user in prompt and correction.user in prompt and 'Passwort' not in prompt
    assert 'Mitteilung' not in prompt and 'Früherer Chat' in prompt and 'Pause' not in prompt
    assert not request['tools'] and request['pseudonymization_enabled'] and request['usage_context'].purpose == 'compaction'
    live.pseudonymize = False
    assert state.checkpoint.originals == (first, correction) and len(live.history) == 8
    prior = state.checkpoint
    live.history.extend([controller.Dialogue('Lieber im Mai.', 'Gern.')] * 4)
    complete.return_value = ProviderResult(content='Unvollständig')
    state.schedule(live, tree.factory)
    await state.task
    assert state.checkpoint is prior and len(live.history) == 12
    state.retry_at = 0
    complete.return_value = ProviderResult(content=summary('Planung im Mai; nicht buchen.'))
    state.schedule(live, tree.factory)
    await state.task
    assert 'Nur planen, 600 Euro.' in complete.await_args.kwargs['messages'][-1]['content']
    assert len(live.history) == 8
    words = 'Plane das wie besprochen.'
    args = {'target': 'current', 'turns': [2, 1]}
    if native:
        await test_voice.say(tree, live, 'work', words)
        snapshot = tree.socket.send_json.await_args_list[-2].args[0]['item']['content'][0]['text']
        tool = live.native.snapshot.resolve(controller.Send(**args), words)
    else:
        complete.return_value = ProviderResult(tool_calls=[ToolCall('send', 'session_send', args)])
        async with tree.factory() as db:
            snapshot = controller.conversation_input(list(live.history), None, words, checkpoint=state.checkpoint)
            tool = await converse(db, **await steering.conversation_target(db, live), snapshot=snapshot, text=words)
        snapshot = complete.await_args.kwargs['messages'][-1]['content']
    assert 'Planung im Mai' in json.loads(snapshot)['earlierDiscussion']
    assert tool._dialogue == (first, correction)
    state.reset(switch=True)
    inherited = controller.conversation_input([], None, checkpoint=state.checkpoint)
    assert 'Planung im Mai' in inherited.text and inherited.resolve(controller.Send(**args), words) is None
    await tree.coordinator.stop(live.id)
    assert not state.checkpoint.summary and not state.checkpoint.originals


async def test_stale_compaction_cannot_replace_newer_speech(voice_db):
    live, _ = await test_voice.begin(voice_db)
    state = live.compaction
    state.trigger = 1
    live.history.extend([controller.Dialogue('Wie geplant?', 'Ja.') for _ in range(12)])
    entered, finish = asyncio.Event(), asyncio.Event()

    async def delayed(*args, **kwargs):
        entered.set()
        await finish.wait()
        return ProviderResult(content=summary('Veraltet'))

    controller.ProviderService.complete.side_effect = delayed
    state.schedule(live, voice_db.factory)
    async with asyncio.timeout(5):
        await entered.wait()
    worker = state.task
    state.schedule(live, voice_db.factory)
    assert state.task is worker
    live.history[0] = controller.Dialogue('Geändert.', 'Verstanden.')
    finish.set()
    await worker
    assert not state.checkpoint.summary and live.history[0].user == 'Geändert.'

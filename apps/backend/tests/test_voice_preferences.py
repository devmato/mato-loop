from uuid import uuid4

import test_voice

from mato_loop_backend.models import ChatSession
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.models import PLAN_PROFILE_ID, AiProviderSettings, ModelConfig
from mato_loop_backend.voice.preferences import Preferences
from mato_loop_backend.voice.questions import Confirmation

voice_db = test_voice.voice_db


async def test_spoken_settings_require_a_played_confirmation_and_change_only_selected_agent(voice_db):
    async with voice_db.factory() as db:
        ai = await SettingsStore.load(db, AiProviderSettings)
        worker = ModelConfig(provider_id=ai.models[1].provider_id, model_id='Analyse', discovery_metadata={
            'reasoning_efforts': ['low', 'high'], 'default_reasoning_effort': 'low',
        })
        ai.models.append(worker)
        await SettingsStore.save(db, ai)
        await db.commit()
    live, _ = await test_voice.begin(voice_db)
    submit = voice_db.coordinator.submit
    profile = Preferences(action='profile', value='Plan')
    await submit(live, 'invented', 'Anderes Profil', hint=profile)
    assert live.confirmation is None
    await submit(live, 'first', 'Profil Plan', hint=profile)
    await submit(live, 'too-early', 'Ja', hint=Confirmation(action='approve'))
    async with voice_db.factory() as db:
        assert (await db.get(ChatSession, live.session_id)).agent_profile_id != PLAN_PROFILE_ID
    profiles = await submit(live, 'profiles', 'Welche Profile gibt es?', hint=Preferences(action='profiles'))
    position = profiles.facts['labels'].index('Plan') + 1
    await voice_db.coordinator._speak(live, profiles, origin='navigation')
    await test_voice.finish_playback(voice_db.coordinator, live)
    for words, tool, field, value in [
        (f'Nummer {position}', Preferences(action='profile', number=position), 'Agentenprofil', 'Plan'),
        ('Modell Analyse', Preferences(action='model', value='Analyse'), 'Arbeitsmodell', 'Analyse'),
        ('Denkstufe hoch', Preferences(action='reasoning', effort='high'), 'Denkstufe', 'Hoch'),
    ]:
        prompt = await submit(live, tool.action, words, hint=tool)
        assert prompt.facts['event'] == 'confirm' and all(part in prompt.facts['scope'] for part in (field, value))
        live.prompt_played('confirmation')
        await submit(live, f'confirm-{tool.action}', 'Ja', hint=Confirmation(action='approve'))
    async with voice_db.factory() as db:
        chat = await db.get(ChatSession, live.session_id)
        assert chat.agent_profile_id == PLAN_PROFILE_ID
        assert chat.session_profile['agent_models'] == {str(PLAN_PROFILE_ID): {
            'model_id': str(worker.id), 'reasoning_effort': 'high',
        }}
    levels = await submit(live, 'levels', 'Welche Denkstufen gibt es?', hint=Preferences(action='efforts'))
    assert levels.facts == {'event': 'options', 'category': 'efforts', 'labels': ['Niedrig', 'Hoch'], 'more': False}
    settings = await submit(live, 'read', 'Was ist eingestellt?', hint=Preferences(action='settings'))
    assert settings.facts == {'event': 'settings', 'profile': 'Plan', 'model': 'Analyse', 'effort': 'Hoch'}


async def test_preference_number_uses_played_order_and_rechecks_identity(voice_db):
    async with voice_db.factory() as db:
        ai = await SettingsStore.load(db, AiProviderSettings)
        worker = ModelConfig(provider_id=ai.models[1].provider_id, model_id='Analyse')
        ai.models.append(worker)
        await SettingsStore.save(db, ai)
        await db.commit()
    live, _ = await test_voice.begin(voice_db)
    coordinator = voice_db.coordinator
    choose = Preferences(action='model', number=2)
    listing = Preferences(action='models')
    await coordinator.submit(live, 'unplayed', 'Welche Modelle?', hint=listing)
    await coordinator.submit(live, 'early', 'Das zweite.', hint=choose)
    assert not live.confirmation
    reply = await coordinator.submit(live, 'list', 'Welche Modelle?', hint=listing)
    await coordinator._speak(live, reply, origin='navigation')
    assert '2: Analyse' in live.playback.text
    await test_voice.finish_playback(coordinator, live)
    async with voice_db.factory() as db:
        ai.models.reverse()
        await SettingsStore.save(db, ai)
        await db.commit()
    prompt = await coordinator.submit(live, 'pick', 'Das zweite.', hint=choose)
    assert 'Analyse' in prompt.facts['scope'] and live.confirmation[1].selection == worker.id
    live.prompt_played('confirmation')
    async with voice_db.factory() as db:
        ai.models[0] = worker.model_copy(update={'id': uuid4()})
        await SettingsStore.save(db, ai)
        await db.commit()
    changed = await coordinator.submit(live, 'yes', 'Ja', hint=Confirmation(action='approve'))
    assert changed.facts == {'event': 'selection_changed', 'saved': False}

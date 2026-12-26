import pytest
import test_voice
from sqlalchemy import select

from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project
from mato_loop_backend.settings.models import BUILD_PROFILE_ID, GENERAL_PROFILE_ID
from mato_loop_backend.settings.session_profiles import CODING_TEMPLATE_ID
from mato_loop_backend.voice import controller

voice_db = test_voice.voice_db


@pytest.mark.parametrize('standalone', [True, False])
async def test_only_confirmed_new_chat_receives_original_spoken_work(voice_db, standalone):
    async with voice_db.factory() as db:
        project = Project(user_id=voice_db.user.id, name='Sonobin', default_session_template_id=CODING_TEMPLATE_ID)
        db.add(project)
        await db.commit()
    live, _ = await test_voice.begin(voice_db)
    submit = voice_db.coordinator.submit
    discussion = controller.Dialogue('Der Linux-Build ist rot.', 'Soll ich die CI prüfen?')
    live.history.extend([('Früherer Chat', 'Andere Aufgabe'), controller.Dialogue('Hallo!', 'Hi!'), discussion])
    tool = controller.Switch(target='current', create=True, standalone=standalone, start_work=True,
                             profile='' if standalone else 'Build', turns=[] if standalone else [2])
    words = ('Öffne einen neuen Chat und prüfe die CI.' if standalone else
             'Öffne einen neuen Chat im Projekt mit Build und prüfe das wie besprochen.')
    tool = controller.conversation_input(list(live.history), None).resolve(tool, words)
    assert tool is not None
    prompt = await submit(live, 'new', words, hint=tool)
    if not standalone:
        prompt = await submit(live, 'project', 'Sonobin', hint=test_voice.choose_option(live, 'Sonobin'))
        assert 'Sonobin' in prompt and 'Gesprächs dorthin übertragen' in prompt
    assert 'Auftrag starten' in prompt and ('ohne Projekt' if standalone else 'Build') in prompt
    AgentRuntime._schedule_run.assert_not_called()
    live.prompt_played('confirmation')
    await submit(live, 'confirmed', 'Ja')
    async with voice_db.factory() as db:
        chat = await db.get(ChatSession, live.session_id)
        run = (await db.scalars(select(AgentRun))).one()
        message = await db.get(Message, run.input_message_id)
        assert chat.id != voice_db.session.id and chat.project_id == (None if standalone else project.id)
        assert run.agent_profile_id == (GENERAL_PROFILE_ID if standalone else BUILD_PROFILE_ID)
        assert (run.session_id, message.content) == (chat.id, words)
        assert message.provider_data['_matoloop'].get('voiceContext') == (None if standalone else [discussion._asdict()])


async def test_new_chat_rejects_profile_outside_destination_template(voice_db):
    live, _ = await test_voice.begin(voice_db)
    tool = controller.Switch(target='current', create=True, standalone=True, start_work=True, profile='Build')
    await voice_db.coordinator.submit(live, 'new', 'Neuer Chat ohne Projekt mit Build, prüfe die CI.', hint=tool)
    assert not live.confirmation and live.session_id == voice_db.session.id

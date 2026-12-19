import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import aiohttp
import pytest
from fastapi import WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.api.routes import voice as voice_api
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.base import Base
from mato_loop_backend.db.changes import ChangeTrackingSession
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    ContextSummary,
    Message,
    UserAccount,
    VoiceConnection,
    VoiceDelegation,
)
from mato_loop_backend.providers import lemonade
from mato_loop_backend.providers.realtime import transport
from mato_loop_backend.providers.realtime.settings import InternalVoiceConfig, realtime_models
from mato_loop_backend.security import store_credential
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.models import (
    AiProviderSettings,
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelDefaultsSettings,
    TrustLevel,
)
from mato_loop_backend.voice import approvals as voice_approvals
from mato_loop_backend.voice import delegation
from mato_loop_backend.voice import internal as internal_voice
from mato_loop_backend.voice import service as voice


def test_non_realtime_models_skip_inventory_comparisons(monkeypatch):
    provider = LlmProviderConfig(
        name="Voice", adapter_type="openai-realtime", credential_id=uuid4(),
    )
    settings = AiProviderSettings(providers=[provider], models=[
        ModelConfig(provider_id=provider.id, model_id=f"chat-{index}") for index in range(3)
    ])
    comparisons = Mock(return_value=False)
    monkeypatch.setattr(ModelConfig, "__eq__", comparisons)
    assert list(realtime_models(settings)) == []
    comparisons.assert_not_called()


@pytest.mark.parametrize(
    ("capability", "resource_type", "payload", "expected"),
    [
        ("filesystem.read", "root_path", {}, True),
        ("filesystem.delete", "root_path", {}, False),
        ("secrets.access", "personal_variable_collection", {}, False),
        ("shell.write", "shell_command", {"shellCategories": ["write", "delete"]}, False),
        ("filesystem.write", "root_path", {"sensitiveAccess": True}, False),
        ("memory.write", "memory_collection", {}, False),
    ],
)
def test_voice_approval_policy(capability, resource_type, payload, expected):
    approval = ApprovalRequest(
        user_id=uuid4(),
        request_type="agent_action",
        action_kind="shell_run",
        risk_level="medium",
        title="Aktion",
        summary="Zusammenfassung",
        capability=capability,
        resource_type=resource_type,
        resource_scope="scope",
        payload=payload,
        available_decisions=["allow_once", "deny"],
        status="pending",
    )
    assert voice_approvals.voice_approval_allowed(approval, TrustLevel.PRIVATE) is expected
    assert voice_approvals.voice_approval_allowed(approval, TrustLevel.PUBLIC) is False


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("Sagen wir mal ja.", "approve"),
        ("Ja, mach ruhig!", "approve"),
        ("Klar, kannst du machen.", "approve"),
        ("Nein, lieber nicht.", "deny"),
        ("Ja?", "repeat"),
        ("Mhm", "repeat"),
        ("In welchem Buch genau?", "explain"),
        ("Ja, aber unter einem anderen Namen.", None),
        ("Nein, nicht erlauben.", "deny"),
        ("Ja, aber bitte nicht genehmigen.", None),
        ("Gib mir mehr Informationen dazu.", "explain"),
        ("Vielleicht später.", None),
    ],
)
def test_voice_approval_transcript_intent(text, intent):
    assert voice_approvals.voice_approval_intent(text) == intent


@pytest.fixture
async def voice_db(request, monkeypatch, tmp_path):
    if not request.config.getoption("--voice-db"):
        pytest.skip("requires the development PostgreSQL database")
    config = get_runtime_config()
    schema = f"voice_test_{uuid4().hex}"
    admin = create_async_engine(config.database_url, poolclass=NullPool)
    engine = create_async_engine(config.database_url, poolclass=NullPool, connect_args={"server_settings": {"search_path": f"{schema},public"}})
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(voice, "AsyncSessionFactory", factory)
    monkeypatch.setattr(voice, "schedule_diagnostic_event", Mock())
    monkeypatch.setattr(config, "data_dir", tmp_path)
    monkeypatch.setattr(config, "embedding_enabled", False)
    monkeypatch.setattr(AgentRuntime, "_schedule_run", Mock())
    coordinator = voice.VoiceCoordinator()
    socket = SimpleNamespace(closed=False, send_json=AsyncMock(), receive=AsyncMock())
    queue = asyncio.Queue()
    socket.receive.side_effect = queue.get

    @asynccontextmanager
    async def connect(*_args, **_kwargs):
        yield socket

    monkeypatch.setattr(transport, "connect_controller", connect)
    monkeypatch.setattr(transport, "negotiate", AsyncMock(return_value=transport.RealtimeCall("rtc_test", "v=0\r\nanswer")))
    monkeypatch.setattr(transport, "hangup", AsyncMock())
    async with admin.begin() as db:
        await db.execute(CreateSchema(schema))
    try:
        async with engine.begin() as db:
            await db.run_sync(lambda connection: Base.metadata.create_all(connection, checkfirst=False))
        async with factory() as db:
            user = UserAccount(username="voice-test", is_admin=True)
            db.add(user)
            await db.flush()
            credential = await store_credential(db, owner_id=None, kind="azure-openai-realtime-api-key", label="Test", payload={"api_key": "test-key"})
            provider = LlmProviderConfig(name="Voice", adapter_type="azure-openai-realtime", credential_id=credential.id,
                                         config={"base_url": "https://voice.openai.azure.com/openai/v1"}, pseudonymization_enabled=False)
            model = ModelConfig(provider_id=provider.id, model_id="voice-deployment", capabilities={ModelCapability.REALTIME_AUDIO},
                                trust_level=getattr(request, "param", None))
            worker_provider = LlmProviderConfig(name="Worker", adapter_type="openai-compatible", pseudonymization_enabled=False, config={"base_url": "https://worker.example/v1"})
            worker = ModelConfig(provider_id=worker_provider.id, model_id="worker")
            await SettingsStore.save(db, AiProviderSettings(providers=[provider, worker_provider], models=[model, worker]))
            await SettingsStore.save(db, ModelDefaultsSettings(default_model_id=worker.id, realtime_model_id=model.id))
            session = ChatSession(user_id=user.id, title="Voice test", memory_mode="disabled")
            db.add(session)
            await db.commit()
        yield SimpleNamespace(factory=factory, coordinator=coordinator, user=user, session=session, model=model, queue=queue, socket=socket)
    finally:
        await coordinator.shutdown()
        await engine.dispose()
        async with admin.begin() as db:
            await db.execute(DropSchema(schema, cascade=True))
        await admin.dispose()


async def begin(tree):
    async with tree.factory() as db:
        result = await tree.coordinator.start(db, tree.session.id, tree.user.id, "v=0\r\n", tree.model.id)
    live = next(iter(tree.coordinator.live.values()))
    await tree.queue.put(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({
        "type": "session.updated", "session": {
            "audio": {"input": {"turn_detection": {"type": "server_vad", "create_response": False}}},
            "output_modalities": ["audio"],
            "tools": [],
        },
    })))
    for _ in range(100):
        if live.phase != "starting":
            break
        await asyncio.sleep(.01)
    assert live.phase == "listening", live.error_code
    return live, result


async def test_voice_admission_transcript_deduplication_and_barge_in(voice_db):
    tree = voice_db
    live, _ = await begin(tree)
    async with tree.factory() as db:
        with pytest.raises(SessionServiceError, match="voice.busy"):
            await tree.coordinator.start(db, tree.session.id, tree.user.id, "v=0\r\n", tree.model.id)
        with pytest.raises(AgentRunError, match="voice.busy"):
            await AgentRuntime.start(db, tree.session, "Text cannot start concurrently.")
        with pytest.raises(AgentRunError, match="voice.busy"):
            await AgentRuntime.start(db, tree.session, "No reserved task.", voice_connection_id=live.id)
    configured = tree.socket.send_json.await_args_list[0].args[0]["session"]
    assert configured["audio"]["input"]["turn_detection"]["create_response"] is False
    assert configured["tools"] == [] and configured["tool_choice"] == "none"
    await say(tree, live, "user-1", "Hello")
    await tree.coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed",
                                        "item_id": "user-1", "transcript": "Duplicate"})
    await tree.coordinator.event(live, {"type": "response.output_audio_transcript.done",
                                        "item_id": "assistant-1", "transcript": "Not an agent reply"})
    AgentRuntime._schedule_run.assert_called_once()
    async with tree.factory() as db:
        messages = (await db.scalars(select(Message).where(Message.session_id == tree.session.id))).all()
        assert [(message.role, message.content) for message in messages] == [("user", "Hello")]
        assert messages[0].provider_data["_matoloop"]["voice"] is True


async def say(tree, live, item_id, text):
    for kind in ("speech_started", "speech_stopped"):
        await tree.coordinator.event(live, {"type": f"input_audio_buffer.{kind}", "item_id": item_id})
    await tree.coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed",
                                        "item_id": item_id, "transcript": text})


async def finish_playback(coordinator, live, response_id="playback"):
    await coordinator.event(live, {"type": "response.created", "response": {
        "id": response_id, "metadata": {"matoloop_phase": "speech"},
    }})
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": response_id})
    await coordinator.event(live, {"type": "response.done", "response": {"id": response_id, "status": "completed"}})
    assert live.active_voice_approval is None
    await coordinator.event(live, {"type": "output_audio_buffer.stopped", "response_id": response_id})


async def test_realtime_rejects_autonomous_answers_and_model_tools(monkeypatch):
    coordinator, live, _ = _result_announcement_setup(monkeypatch, 0)
    for event in [
        {"type": "session.updated", "session": {"audio": {"input": {"turn_detection": {
            "type": "server_vad", "create_response": True,
        }}}, "output_modalities": ["audio"], "tools": []}},
        {"type": "response.created", "response": {"id": "unexpected"}},
        {"type": "response.output_item.done", "item": {"type": "function_call", "name": "voice_approval"}},
    ]:
        with pytest.raises(SessionServiceError, match="voice.protocolError"):
            await coordinator.event(live, event)


async def test_voice_initialization_wakes_browser_without_waiting_for_poll(voice_db, monkeypatch):
    tree = voice_db
    async with tree.factory() as db:
        result = await tree.coordinator.start(db, tree.session.id, tree.user.id, "v=0\r\n", tree.model.id)
    login = SimpleNamespace(user=tree.user, login_id=uuid4(), expires_at=datetime.now(UTC) + timedelta(minutes=1))
    monkeypatch.setattr(voice_api, "_origin_allowed", lambda *_: True)
    monkeypatch.setattr(voice_api, "_browser_login", AsyncMock(return_value=login))
    monkeypatch.setattr(voice_api, "AsyncSessionFactory", tree.factory)
    monkeypatch.setattr(voice_api, "voice_coordinator", tree.coordinator)

    async def send(state):
        if state["phase"] == "listening":
            raise WebSocketDisconnect()
        tree.queue.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({
            "type": "session.updated", "session": {"audio": {"input": {"turn_detection": {"type": "server_vad", "create_response": False}}},
                                                "output_modalities": ["audio"],
                                                "tools": []},
        })))

    socket = SimpleNamespace(
        accept=AsyncMock(), close=AsyncMock(), send_json=AsyncMock(side_effect=send),
        receive_text=asyncio.Event().wait,
    )
    async with asyncio.timeout(1.5):
        await voice_api.control(socket, tree.session.id, UUID(result["connectionId"]))
    assert socket.send_json.call_args_list[-1].args[0]["phase"] == "listening"


async def _start_internal_voice(tree):
    async with tree.factory() as db:
        settings = await SettingsStore.load(db, AiProviderSettings)
        asr_provider = LlmProviderConfig(name="ASR", adapter_type="lemonade", config={"base_url": "http://asr.example/v1"})
        asr = ModelConfig(provider_id=asr_provider.id, model_id="whisper", capabilities={ModelCapability.AUDIO_TRANSCRIPTION})
        chat = settings.models[1]
        tts = ModelConfig(provider_id=chat.provider_id, model_id="speech", capabilities={ModelCapability.SPEECH_GENERATION})
        provider = LlmProviderConfig(name="Voice stack", adapter_type="internal-realtime")
        model = ModelConfig(
            provider_id=provider.id, model_id="voice-stack", capabilities={ModelCapability.REALTIME_AUDIO},
            config=InternalVoiceConfig(
                asr_model_id=asr.id, chat_model_id=chat.id, tts_model_id=tts.id, voice="test",
            ).model_dump(mode="json"),
        )
        settings.providers.extend([asr_provider, provider])
        settings.models.extend([asr, tts, model])
        await SettingsStore.save(db, settings)
        await db.commit()
        result = await tree.coordinator.start(db, tree.session.id, tree.user.id, None, model.id)
    assert result["transport"] == "pcm"
    connection_id = UUID(result["connectionId"])
    live = tree.coordinator.live[connection_id]
    assert live.internal is not None
    return live, asr


async def test_internal_voice_streams_and_interrupts_without_ending_the_chat(voice_db, monkeypatch):
    tree = voice_db
    live, asr = await _start_internal_voice(tree)
    connection_id = live.id
    login = SimpleNamespace(user=tree.user, login_id=uuid4(), expires_at=datetime.now(UTC) + timedelta(minutes=1))
    monkeypatch.setattr(voice_api, "_origin_allowed", lambda *_: True)
    monkeypatch.setattr(voice_api, "_browser_login", AsyncMock(return_value=login))
    monkeypatch.setattr(voice_api, "AsyncSessionFactory", tree.factory)
    monkeypatch.setattr(voice_api, "voice_coordinator", tree.coordinator)
    monkeypatch.setattr(internal_voice, "AsyncSessionFactory", tree.factory)
    transcribe = AsyncMock(return_value="Nächste Frage")
    monkeypatch.setattr(lemonade, "transcribe_audio", transcribe)

    async def speak(*_, force_pseudonymization):
        assert force_pseudonymization
        yield b"\x02\x00" * 240

    monkeypatch.setattr(internal_voice, "stream_voice_pcm", speak)
    received: asyncio.Queue = asyncio.Queue()
    sent: asyncio.Queue = asyncio.Queue()
    socket = SimpleNamespace(accept=AsyncMock(), close=AsyncMock(), receive=received.get,
                             send_json=sent.put, send_bytes=sent.put)

    async def wait_for(predicate):
        while not predicate(value := await sent.get()):
            pass
        return value

    def frame(data):
        received.put_nowait({"type": "websocket.receive", "bytes": data})

    def text(data):
        received.put_nowait({"type": "websocket.receive", "text": data})

    def say_turn():
        for _ in range(3):
            frame(b"\x00\x10" * 320)
        for _ in range(30):
            frame(bytes(640))

    controller = asyncio.create_task(voice_api.control(socket, tree.session.id, connection_id))
    try:
        async with asyncio.timeout(5):
            await wait_for(lambda value: isinstance(value, dict) and value.get("phase") == "listening")
            live.internal.announce("Erste Antwort")
            assert await wait_for(lambda value: isinstance(value, bytes)) == b"\x02\x00" * 240
            first = await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "done")
            say_turn()
            await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "clear")
            while not AgentRuntime._schedule_run.called:
                await asyncio.sleep(.01)
            await live.internal._response
            live.internal.announce("Zweite Antwort")
            second = await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "done")
            text(f"playback_done:{first['playbackId']}")
            text(f"playback_done:{second['playbackId']}")
            await live.internal._response
            assert live.phase == "listening"
            text("end")
            await controller
    finally:
        if not controller.done():
            controller.cancel()
            await asyncio.gather(controller, return_exceptions=True)
    assert transcribe.call_args.kwargs["model"] == asr.model_id
    AgentRuntime._schedule_run.assert_called_once()
    async with tree.factory() as db:
        assert list(await db.scalars(select(Message.content).where(Message.session_id == tree.session.id))) == ["Nächste Frage"]


def test_internal_voice_preserves_short_words_but_ignores_noise():
    assert all(voice._noise(text) for text in ("", "...", "*puff*", "[Musik]", "[Applaus]"))
    assert not any(voice._noise(text) for text in ("Ja", "Nein!", "Stopp", "Spiele [Musik]", "7"))


@pytest.mark.parametrize("mode", ["internal", "external", "adaptive"])
async def test_voice_uses_chat_run_and_speaks_result_once_when_idle(voice_db, skill_library, monkeypatch, mode):
    from mato_loop_backend.providers.base import ProviderResult, ToolCall

    tree = voice_db
    prompts = ["*puff*", "Wie wird das Wetter?", "In Bonn."]
    external = mode != "internal"
    if mode == "adaptive":
        async with tree.factory() as db:
            settings = await SettingsStore.load(db, AiProviderSettings)
            target = {"model_id": str(settings.models[1].id)}
            owner = LlmProviderConfig(name="Router", adapter_type="adaptive", config={"classifier": target})
            virtual = ModelConfig(provider_id=owner.id, model_id="auto", config=dict.fromkeys(("fast", "thorough", "expert"), target))
            settings.providers.append(owner)
            settings.models.append(virtual)
            await SettingsStore.save(db, settings)
            session = await db.get(ChatSession, tree.session.id)
            session.model_config_id = virtual.id
            await db.commit()
        monkeypatch.setattr("mato_loop_backend.agent.adaptive.adaptive_classifier.classify", AsyncMock(return_value=1))
    live, _ = await (begin(tree) if external else _start_internal_voice(tree))
    monkeypatch.setattr(internal_voice, "AsyncSessionFactory", tree.factory)
    monkeypatch.setattr(lemonade, "transcribe_audio", AsyncMock(side_effect=prompts))
    direct = ToolCall("search", "web_search", {"query": "Bonn"})
    dispatched = ToolCall("indirect", "call_tool", {"name": "web_search", "arguments": {"query": "Bonn"}})
    lookup = ToolCall("delegate", "task", {"tasks": [{"description": "Wetter", "prompt": "Check weather in Bonn"}]})
    complete = AsyncMock(side_effect=[
        ProviderResult(tool_calls=[dispatched if external else direct]),
        ProviderResult(tool_calls=[lookup]), ProviderResult(content="Es regnet."),
    ])
    monkeypatch.setattr("mato_loop_backend.agent.subagents.AsyncSessionFactory", tree.factory)
    monkeypatch.setattr("mato_loop_backend.providers.service.ProviderService.complete", complete)
    spoken = []

    async def speak(target, text, *args, **kwargs):
        spoken.append(text)
        yield bytes(240)

    async def sent(event):
        if event.get("audio") == "done":
            live.internal.playback_done(event["playbackId"])

    monkeypatch.setattr(internal_voice, "stream_voice_pcm", speak)
    if external:
        async def send(event):
            if event["type"] == "response.create":
                response = event["response"]
                assert response["conversation"] == "none" and response["tools"] == []
                spoken.append(response["input"][0]["content"][0]["text"])

        tree.socket.send_json.side_effect = send
    else:
        await live.internal.attach(SimpleNamespace(send_json=sent, send_bytes=AsyncMock()))

    async def turn(index):
        if external:
            await say(tree, live, str(index), prompts[index])
        else:
            live.internal._submit()
            await live.internal._response

    async def listen(count):
        async with asyncio.timeout(5):
            while len(spoken) < count:
                await asyncio.sleep(.01)
            if external:
                await finish_playback(tree.coordinator, live, str(count))
            else:
                await live.internal._response

    await turn(0)
    AgentRuntime._schedule_run.assert_not_called()
    await turn(1)
    AgentRuntime._schedule_run.assert_called_once()
    complete.assert_not_called()
    async with tree.factory() as db:
        task = (await db.scalars(select(VoiceDelegation))).one()
        run = await db.get(AgentRun, task.run_id)
        assert run.agent_profile_id == tree.session.agent_profile_id
        settings = await SettingsStore.load(db, AiProviderSettings)
        if mode == "adaptive":
            assert run.model_config_id == virtual.id
            await AgentRuntime._prepare_run(db, run, input_message=await db.get(Message, run.input_message_id))
        assert run.model_config_id == settings.models[1].id
        run.status = "running"
        db.add(Message(session_id=tree.session.id, role="assistant", content="Host update", trust_level=run.trust_level,
                       provider_data={"_matoloop": {"runId": str(run.id), "continuationSegment": True, "origin": "host"}}))
        await db.flush()
        db.add(Message(session_id=tree.session.id, role="assistant", content="Ich schaue nach.", trust_level=run.trust_level,
                       provider_data={"_matoloop": {"runId": str(run.id), "continuationSegment": True}}))
        await db.commit()
    live.result_check_pending = True
    live.result_wakeup.set()
    await listen(1)
    assert spoken == ["Ich schaue nach."]
    monkeypatch.setitem(AgentRuntime._tasks, run.id, asyncio.current_task())
    monkeypatch.setattr(AgentRuntime, "_cancellable_runs", {run.id})
    monkeypatch.setattr(AgentRuntime, "_continuation_wakeups", {})
    await turn(2)
    live.user_speaking = True
    # Keep real tool dispatch and child admission, stub only the background worker.
    finished = asyncio.get_running_loop().create_future()
    finished.set_result(None)
    AgentRuntime._schedule_run.return_value = finished
    async with tree.factory() as db:
        run = await db.get(AgentRun, run.id)
        await AgentRuntime._execute_loop(db, run)
        child = (await db.scalars(select(ChatSession).where(ChatSession.parent_session_id == tree.session.id))).one()
        assert child.spawned_by_tool_call_id == lookup.id
        run.status, run.completed_at = "completed", datetime.now(UTC)
        await db.commit()
        await delegation.reconcile(db)
    assert not await tree.coordinator._announce(live)
    live.user_speaking = False
    live.result_check_pending = True
    live.result_wakeup.set()
    await listen(2)
    assert spoken == ["Ich schaue nach.", "Es regnet."]
    before, retry, final = (call.kwargs for call in complete.await_args_list)
    assert {"task", "web_search"} <= {tool["name"] for tool in before["tools"]}
    assert before["tools"] == retry["tools"] == final["tools"]
    assert before["messages"][0] == retry["messages"][0] == final["messages"][0]
    assert "Nothing ran." in str(retry["messages"])
    assert "Only task is executable" in str(before["messages"])
    if not external:
        assert complete.call_args.kwargs["pseudonymization_enabled"] is True
    assert "Live voice:" in str(complete.call_args.kwargs["messages"])
    assert "Default to direct work." not in str(complete.call_args.kwargs["messages"])
    assert "In Bonn." in str(complete.call_args.kwargs["messages"])
    async with tree.factory() as db:
        assert list(await db.scalars(select(Message.content).where(Message.session_id == tree.session.id,
                                     Message.role.in_(("user", "assistant")), Message.content != "",
                                     Message.provider_data["_matoloop"]["origin"].as_string().is_distinct_from("host"))
                                     .order_by(Message.created_at))) == [
            "Wie wird das Wetter?", "Ich schaue nach.", "In Bonn.", "Es regnet.",
        ]
        assert list(await db.scalars(select(Message.tool_call_id).where(Message.session_id == tree.session.id,
                                                                       Message.role == "tool"))) == [lookup.id]


async def test_voice_tasks_stay_in_chat_are_idempotent_and_do_not_accept_spoken_approval(voice_db):
    tree = voice_db
    live, _ = await begin(tree)
    for _ in range(2):
        await tree.coordinator.submit(live, "call-one", "/build Describe this repository.")
    async with tree.factory() as db:
        tasks = (await db.scalars(select(VoiceDelegation))).all()
        assert len(tasks) == 1
        task = tasks[0]
        work = await db.get(ChatSession, task.work_session_id)
        run = await db.get(AgentRun, task.run_id)
        assert [session.id for session in (await db.scalars(select(ChatSession))).all()] == [tree.session.id]
        assert work.id == tree.session.id and run.session_id == work.id
        await tree.coordinator.validate(db, live)
        task.run_id = None
        await db.commit()
        await delegation.reconcile(db)
        assert task.run_id == run.id
        run.status = "waiting_approval"
        await db.commit()
    assert "Chat" in await tree.coordinator.submit(live, "spoken-yes", "Yes, approve it.")
    ended_id = live.id
    await tree.coordinator.stop(live.id)
    live, _ = await begin(tree)
    async with tree.factory() as db:
        assert (await db.get(AgentRun, task.run_id)).status == "waiting_approval"
        assert (await db.get(VoiceConnection, ended_id)).status == "ended"
        run = await db.get(AgentRun, task.run_id)
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        result = Message(session_id=work.id, role="assistant", content="Private worker evidence", trust_level="private")
        db.add(result)
        await db.flush()
        run.result_message_id = result.id
        await db.commit()
        await delegation.reconcile(db)
        await delegation.reconcile(db)
        receipts = (await db.scalars(select(Message).where(Message.session_id == tree.session.id))).all()
        assert sum("Private worker evidence" in message.content for message in receipts) == 1
        assert (await db.get(VoiceDelegation, task.id)).result_message_id == result.id
    await tree.coordinator._announce(live)
    assert sum(call.args[0]["type"] == "response.create" for call in tree.socket.send_json.await_args_list) == 1


async def _await_voice_approval_announcement(live):
    live.result_check_pending = True
    live.result_wakeup.set()
    async with asyncio.timeout(3):
        while live.playback is None or live.playback.origin != "approval":
            await asyncio.sleep(.01)


@pytest.mark.parametrize("voice_db", [TrustLevel.PRIVATE], indirect=True)
@pytest.mark.parametrize(("answer", "expected"), [
    ("Sagen wir mal ja.", "allow_once"),
    ("Nein, nicht erlauben.", "deny"),
    ("Ja, mach ruhig.", "allow_once"),
    ("Wie wird das Wetter?", "topic"),
    ("Ja.", "expired"),
    ("Mach das.", "detached"),
    ("Ja, bitte.", "sensitive"),
])
async def test_spoken_approval_uses_host_decision_without_model_tool(
    voice_db, monkeypatch, answer, expected,
):
    from mato_loop_backend.agent import subagents

    tree = voice_db
    live, _ = await begin(tree)
    child = answer != "Sagen wir mal ja."
    async with tree.factory() as db:
        run = AgentRun(session_id=tree.session.id, status="running" if child else "waiting_approval")
        db.add(run)
        await db.flush()
        waiting = run
        if child:
            session = ChatSession(user_id=tree.user.id, parent_session_id=tree.session.id, spawned_by_run_id=run.id,
                                  spawned_by_tool_call_id="book", spawn_index=0)
            db.add(session)
            await db.flush()
            waiting = AgentRun(session_id=session.id, status="waiting_approval")
            db.add(waiting)
            await db.flush()
            monkeypatch.setitem(subagents._children, run.id, {waiting.id: subagents.ChildTask(
                session.id, waiting.id, "BookStack", asyncio.current_task(),
            )})
        task = VoiceDelegation(
            user_id=tree.user.id,
            source_session_id=tree.session.id,
            work_session_id=tree.session.id,
            run_id=run.id,
            status=run.status,
        )
        approval = ApprovalRequest(
            user_id=tree.user.id,
            session_id=tree.session.id,
            run_id=waiting.id,
            request_type="agent_action",
            action_kind="integration_operation",
            risk_level="medium",
            title="Seite erstellen?",
            reason="Ich speichere das Rezept „Einfacher Teig“ im Rezeptbuch „Backen“.",
            summary="Der Agent möchte eine Seite in diesem Buch erstellen.",
            capability="knowledge.write",
            resource_type="integration_operation",
            resource_scope="book:21",
            payload={"sensitiveAccess": expected == "sensitive", "displayItems": [{"label": "Kapitel", "value": "Kuchen"}],
                     **(subagents.provenance(session) if child else {})},
            available_decisions=["allow_once", "deny"],
        )
        db.add_all([task, approval])
        await db.commit()
        approval_id = approval.id
    await _await_voice_approval_announcement(live)
    assert live.active_voice_approval is None
    prompt = tree.socket.send_json.call_args.args[0]["response"]["input"][0]["content"][0]["text"]
    await finish_playback(tree.coordinator, live)
    if expected == "sensitive":
        assert "Chat" in prompt and "Einfacher Teig" not in prompt and live.active_voice_approval is None
        return
    assert "Einfacher Teig" in prompt and "Darf ich eine Seite in diesem Buch erstellen?" in prompt

    async def decide(db, current, decision):
        assert current.id == approval_id and decision == expected
        current.status = "denied" if decision == "deny" else "approved"
        current.decision = decision
        current.resolved_at = datetime.now(UTC)
        await db.commit()
        return {"status": current.status, "decision": decision}

    decision = AsyncMock(side_effect=decide)
    monkeypatch.setattr(voice_approvals, "decide_agent_action", decision)
    async with tree.factory() as db:
        hint, = await delegation.tasks_for(db, tree.session, trust=live.trust, spoken_approval_id=live.spoken_approval_id)
        assert hint["approvalVoiceAllowed"] and hint["approvalId"] == str(approval_id)
    if expected == "topic":
        followup = AsyncMock(return_value={})
        monkeypatch.setattr(delegation, "submit", followup)
        await tree.coordinator.submit(live, "something-else", answer)
        await tree.coordinator.submit(live, "late", "Ja")
        assert followup.await_count == 2
    else:
        await say(tree, live, "spoken-details", "Gib mir mehr Informationen dazu.")
        await _await_voice_approval_announcement(live)
        assert "Kapitel: Kuchen" in tree.socket.send_json.call_args.args[0]["response"]["input"][0]["content"][0]["text"]
        assert live.active_voice_approval is None
        await finish_playback(tree.coordinator, live, "explanation")
        if expected == "expired":
            live.approval_deadline = 0
        if expected == "detached":
            subagents._children[run.id].clear()
        confirmation = await tree.coordinator.submit(live, "spoken-approval", answer)
        if expected in {"allow_once", "deny"}:
            assert confirmation == ("" if expected == "allow_once" else "Okay, dann nicht.")
            decision.assert_awaited_once()
        else:
            assert "Chat" in confirmation
    if expected not in {"allow_once", "deny"}:
        decision.assert_not_awaited()
    assert live.active_voice_approval is None


@pytest.mark.parametrize("busy", [False, True])
async def test_task_completion_wakes_voice_without_maintenance(voice_db, monkeypatch, busy):
    tree = voice_db
    factory = async_sessionmaker(
        tree.factory.kw["bind"], expire_on_commit=False, sync_session_class=ChangeTrackingSession,
    )
    monkeypatch.setattr(voice, "AsyncSessionFactory", factory)
    async with factory() as db:
        run = AgentRun(session_id=tree.session.id, status="running")
        db.add(run)
        await db.flush()
        db.add(VoiceDelegation(
            user_id=tree.user.id, source_session_id=tree.session.id,
            work_session_id=tree.session.id, run_id=run.id, status="running",
        ))
        await db.commit()
        run_id = run.id
    live, _ = await begin(tree)
    if busy:
        live.phase = "speaking"
        live.audio_buffer_pending = True
    sent = asyncio.Event()
    original_send = tree.socket.send_json

    async def send(event):
        if event["type"] == "response.create":
            sent.set()

    original_send.side_effect = send
    async with factory() as db:
        run = await db.get(AgentRun, run_id)
        result = Message(session_id=tree.session.id, role="assistant", content="Completed", trust_level="private")
        db.add(result)
        await db.flush()
        run.result_message_id = result.id
        run.status = "completed"
        run.completed_at = datetime.now(UTC)
        await db.commit()
    if busy:
        async def pending():
            while not live.result_check_pending:
                await asyncio.sleep(.01)

        await asyncio.wait_for(pending(), 2)
        assert not sent.is_set()
        live.phase = "listening"
        live.audio_buffer_pending = False
        tree.coordinator._resume(live)
    await asyncio.wait_for(sent.wait(), 2)
    assert sum(call.args[0]["type"] == "response.create" for call in original_send.await_args_list) == 1


def _result_announcement_setup(monkeypatch, count):
    tasks = [SimpleNamespace(
        id=uuid4(), run_id=uuid4(), status="completed", work_session_id=uuid4(), announced=False,
    )
             for _ in range(count)]

    class DB:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def commit(self):
            pass

        async def get(self, *_args):
            return SimpleNamespace(created_at=datetime.now(UTC))

        async def scalar(self, *_args):
            return None

        async def scalars(self, *_args):
            return SimpleNamespace(all=lambda: tasks)

    monkeypatch.setattr(voice, "AsyncSessionFactory", DB)
    monkeypatch.setattr(voice.delegation, "reconcile", AsyncMock())
    monkeypatch.setattr(voice, "schedule_diagnostic_event", Mock())
    live = voice.LiveConnection(
        id=uuid4(), session_id=uuid4(), user_id=uuid4(), model_id=uuid4(),
        endpoint=transport.RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        api_key="secret", binding="", pseudonymize=False,
        trust=TrustLevel.PRIVATE,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    live.phase = "listening"
    coordinator = voice.VoiceCoordinator()
    coordinator.validate = AsyncMock()
    coordinator._task_result = AsyncMock(return_value="Completed")
    return coordinator, live, tasks


@pytest.mark.parametrize("during_playback", [False, True])
async def test_user_speech_during_announcement_does_not_replay_result(monkeypatch, during_playback):
    coordinator, live, tasks = _result_announcement_setup(monkeypatch, 1)
    await coordinator._announce(live)
    started = {"type": "response.created", "response": {"id": "result", "metadata": {"matoloop_phase": "speech"}}}
    if during_playback:
        await coordinator.event(live, started)
        await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "result"})
    await coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": "interrupt"})
    if not during_playback:
        await coordinator.event(live, started)
    await coordinator.event(live, {"type": "response.done", "response": {"id": "result", "status": "cancelled"}})
    if during_playback:
        await coordinator.event(live, {"type": "output_audio_buffer.cleared", "response_id": "result"})
    await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
    await coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed",
                                   "item_id": "interrupt", "transcript": "[Musik]"})
    await coordinator._announce(live)
    sent = [call.args[0]["type"] for call in live.socket.send_json.await_args_list]
    assert live.phase == "listening" and tasks[0].announced
    assert sent.count("response.create") == 1 and "response.cancel" in sent


async def test_multiple_completed_results_are_announced_without_maintenance(monkeypatch):
    coordinator, live, tasks = _result_announcement_setup(monkeypatch, 2)
    listener = asyncio.create_task(coordinator._listen_for_results(live))
    worker = asyncio.create_task(coordinator._process_results(live))
    try:
        async def wait_for_response(count):
            while sum(call.args[0]["type"] == "response.create"
                      for call in live.socket.send_json.await_args_list) < count:
                await asyncio.sleep(.01)

        await asyncio.wait_for(wait_for_response(1), 2)
        await finish_playback(coordinator, live, "first")
        await asyncio.wait_for(wait_for_response(2), 2)
        assert live.notified_tasks == {tasks[0].id, tasks[1].id}
    finally:
        listener.cancel()
        worker.cancel()
        await asyncio.gather(listener, worker, return_exceptions=True)


@pytest.mark.parametrize(("error", "admitted"), [
    (SessionServiceError(409, "agentProfile.selectedUnavailable"), False),
    (AgentRunError("agentProfile.selectedUnavailable"), False),
    (AgentRunError("agentProfile.selectedUnavailable"), True),
])
async def test_rejected_voice_admission_only_releases_unstarted_tasks(voice_db, monkeypatch, error, admitted):
    tree = voice_db
    live, _ = await begin(tree)
    start = delegation.service.start_message

    async def reject(db, *args, **kwargs):
        if admitted:
            await start(db, *args, **kwargs)
        raise error

    monkeypatch.setattr(delegation.service, "start_message", reject)
    with pytest.raises((SessionServiceError, AgentRunError), match="agentProfile.selectedUnavailable"):
        await tree.coordinator.submit(live, "rejected-start", "Search the web.")
    async with tree.factory() as db:
        task = (await db.scalars(select(VoiceDelegation))).one()
        assert task.active == admitted


@pytest.mark.parametrize("status", ["waiting_input", "waiting_approval"])
async def test_voice_followup_preserves_ui_wait(voice_db, status):
    tree = voice_db
    live, _ = await begin(tree)
    await tree.coordinator.submit(live, "start", "Inspect the repository.")
    async with tree.factory() as db:
        run = await db.scalar(select(AgentRun))
        run.status = status
        await db.commit()
    assert "Chat" in await tree.coordinator.submit(live, "correction", "Yes, do that.")
    async with tree.factory() as db:
        assert (await db.get(AgentRun, run.id)).status == status


async def test_only_explicit_task_stop_cancels_the_run(voice_db, monkeypatch):
    tree = voice_db
    live, _ = await begin(tree)
    cancel = AsyncMock()
    monkeypatch.setattr(AgentRuntime, "cancel_and_wait", cancel)
    await tree.coordinator.submit(live, "start", "Inspect the repository.")
    await tree.coordinator.interrupt(live)
    cancel.assert_not_awaited()
    await tree.coordinator.submit(live, "stop", "Stoppe den Auftrag.")
    async with tree.factory() as db:
        cancel.assert_awaited_once_with(await db.scalar(select(AgentRun.id)))


async def test_unknown_voice_dispatch_never_adopts_an_older_chat_run(voice_db):
    tree = voice_db
    async with tree.factory() as db:
        old = AgentRun(session_id=tree.session.id, status="completed")
        task = VoiceDelegation(
            user_id=tree.user.id, source_session_id=tree.session.id,
            work_session_id=tree.session.id, created_at=datetime.now(UTC) - timedelta(seconds=91),
        )
        db.add_all([old, task])
        await db.commit()
        await delegation.reconcile(db)
        assert (task.status, task.run_id) == ("outcome_unknown", None)


@pytest.mark.parametrize(("trust", "protected", "expected"), [
    ("public", False, "Fresh search finding"),
    ("private", False, "Fresh search finding"),
    ("private", True, "<protected finding>"),
])
async def test_only_agent_answer_is_sent_to_realtime_once(voice_db, trust, protected, expected, monkeypatch):
    tree = voice_db
    live, _ = await begin(tree)
    assert live.result_worker is not None
    live.result_worker.cancel()
    await asyncio.gather(live.result_worker, return_exceptions=True)
    if protected:
        live.pseudonymize = True
        monkeypatch.setattr(voice.RequestPseudonymizer, "protect_text", lambda self, text: text.replace(
            "Fresh search finding", "<protected finding>",
        ))
    async with tree.factory() as db:
        message = Message(session_id=tree.session.id, role="assistant", content="Fresh search finding", trust_level=trust)
        db.add(message)
        await db.flush()
        run = AgentRun(
            session_id=tree.session.id, status="completed", result_message_id=message.id,
            model_name="worker", trust_level="private", completed_at=datetime.now(UTC),
        )
        db.add(run)
        await db.flush()
        task = VoiceDelegation(
            user_id=tree.user.id, source_session_id=tree.session.id,
            work_session_id=tree.session.id, run_id=run.id, status="running",
        )
        db.add(task)
        await db.commit()
    async with tree.factory() as db:
        await delegation.reconcile(db)
    await tree.coordinator._announce(live)
    output = tree.socket.send_json.call_args.args[0]["response"]
    assert output["input"][0]["content"][0]["text"] == expected
    await finish_playback(tree.coordinator, live)
    sent = tree.socket.send_json.call_count
    await tree.coordinator._announce(live)
    async with tree.factory() as db:
        assert (await db.get(VoiceDelegation, task.id)).announced
    assert tree.socket.send_json.call_count == sent


async def test_voice_does_not_deliver_a_result_from_another_session():
    db = AsyncMock()
    db.get.return_value = Message(session_id=uuid4(), role="assistant", content="Other chat's answer")
    live = SimpleNamespace(session_id=uuid4())
    task = VoiceDelegation(result_message_id=uuid4())
    assert await voice.VoiceCoordinator()._task_result(db, live, task) == "Das Ergebnis ist nicht verfügbar."


async def test_closing_during_negotiation_hangs_up_the_late_call(voice_db, monkeypatch):
    tree = voice_db
    entered, release = asyncio.Event(), asyncio.Event()

    async def negotiate(*_args, **_kwargs):
        entered.set()
        await release.wait()
        return transport.RealtimeCall("rtc_late", "v=0\r\n")

    monkeypatch.setattr(transport, "negotiate", negotiate)

    async def start():
        async with tree.factory() as db:
            return await tree.coordinator.start(db, tree.session.id, tree.user.id, "v=0\r\n", tree.model.id)

    pending = asyncio.create_task(start())
    await asyncio.wait_for(entered.wait(), 2)
    await tree.coordinator.stop(next(iter(tree.coordinator.live)))
    release.set()
    with pytest.raises(SessionServiceError, match="voice.notActive"):
        await pending
    assert transport.hangup.await_args.kwargs == {"api_key": "test-key", "call_id": "rtc_late"}


async def test_disabling_a_live_model_revokes_the_binding(voice_db):
    tree = voice_db
    live, _ = await begin(tree)
    async with tree.factory() as db:
        settings = await SettingsStore.load(db, AiProviderSettings)
        next(model for model in settings.models if model.id == tree.model.id).enabled = False
        await SettingsStore.save(db, settings)
        await db.commit()
        with pytest.raises(SessionServiceError, match="voice.unavailable"):
            await tree.coordinator.validate(db, live)
    await tree.coordinator.stop(live.id, error_code="voice.unavailable")
    # The result worker can already be closing this connection after revalidation.
    async with asyncio.timeout(2):
        while live.phase == "closing":
            await asyncio.sleep(.01)
    async with tree.factory() as db:
        assert (await db.get(VoiceConnection, live.id)).error_code == "voice.unavailable"


async def test_transcriptions_follow_speech_order_not_provider_completion_order(monkeypatch):
    coordinator, live, _ = _result_announcement_setup(monkeypatch, 0)
    coordinator.submit = AsyncMock(return_value="")
    for item in ("one", "two"):
        await coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": item})
        await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
    for item in ("two", "one", "two"):
        await coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed",
                                       "item_id": item, "transcript": item})
    assert [call.args[2] for call in coordinator.submit.await_args_list] == ["one", "two"]


async def test_interrupted_approval_cannot_authorize_a_later_yes(monkeypatch):
    coordinator, live, _ = _result_announcement_setup(monkeypatch, 0)
    await coordinator._speak(live, "Einmal erlauben?", approval=(uuid4(), uuid4()))
    await coordinator.event(live, {"type": "response.created", "response": {
        "id": "ask", "metadata": {"matoloop_phase": "speech"},
    }})
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "ask"})
    await coordinator.interrupt(live)
    await coordinator.event(live, {"type": "output_audio_buffer.stopped", "response_id": "ask"})
    await coordinator.event(live, {"type": "response.done", "response": {"id": "ask", "status": "completed"}})
    assert live.active_voice_approval is None and live.phase == "listening"


async def test_voice_diagnostics_measure_playback_without_content(monkeypatch):
    clock = Mock(return_value=10.0)
    record = Mock()
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(voice, "schedule_diagnostic_event", record)
    coordinator = voice.VoiceCoordinator()
    live = voice.LiveConnection(
        id=uuid4(), session_id=uuid4(), user_id=uuid4(), model_id=uuid4(),
        endpoint=transport.RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        api_key="secret", binding="", pseudonymize=False,
        trust=TrustLevel.PRIVATE,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    live.phase = "listening"
    await coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": "one"})
    await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
    await coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed",
                                   "item_id": "one", "transcript": "..."})
    clock.return_value = 10.2
    await coordinator._speak(live, "Private speech", origin="turn")
    await coordinator.event(live, {"type": "response.created", "response": {
        "id": "current", "metadata": {"matoloop_phase": "speech"},
    }})
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "previous"})
    clock.return_value = 10.7
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "current"})
    clock.return_value = 11.2
    await coordinator.event(live, {"type": "response.done", "response": {
        "id": "current", "status": "completed", "output": [{"type": "message", "content": [
            {"type": "audio", "transcript": "Private speech"},
        ]}],
    }})
    events = {call.args[1]: call.kwargs for call in record.call_args_list}
    assert {
        "response": events["voice.response_completed"]["payload"]["durationMs"],
        "audio": events["voice.audio_started"]["payload"],
        "connection": events["voice.audio_started"]["correlation_id"],
        "recorded_text": "Private speech" in str(record.call_args_list),
    } == {
        "response": 1000,
        "audio": {
            "origin": "turn", "turnId": str(live.turn_id),
            "requestToAudioMs": 500, "speechStoppedToAudioMs": 700,
        },
        "connection": live.id,
        "recorded_text": False,
    }


async def test_audio_provider_never_receives_checkpoint_or_history(voice_db):
    tree = voice_db
    async with tree.factory() as db:
        source = await db.get(ChatSession, tree.session.id)
        source.session_profile = {"context_state": {
            "revision": 1, "trust_level": "private",
            "blocks": [{"key": "notes", "text": "maintained-token"}],
        }}
        message = Message(session_id=source.id, role="user", content="private-token", trust_level="private")
        db.add(message)
        await db.flush()
        db.add(ContextSummary(session_id=source.id, covered_through_message_id=message.id,
                              content="private-token", estimated_tokens=10))
        await db.commit()
    await begin(tree)
    sent = str(tree.socket.send_json.await_args_list) + str(transport.negotiate.await_args.kwargs["session"].instructions)
    assert "maintained-token" not in sent and "private-token" not in sent

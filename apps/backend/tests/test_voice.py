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
    AgentProfile,
    AiProviderSettings,
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelDefaultsSettings,
    TrustLevel,
)
from mato_loop_backend.voice import approvals as voice_approvals
from mato_loop_backend.voice import context as voice_context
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


def test_task_tool_turn_forbids_duplicate_spoken_acknowledgement():
    assert "entire response must be the agent_task function call" in voice_context.INSTRUCTIONS
    assert "do not emit any audio or text acknowledgement" in delegation.TASK_TOOL["description"].casefold()


@pytest.mark.parametrize(
    ("capability", "resource_type", "payload", "expected"),
    [
        ("filesystem.read", "root_path", {}, True),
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
            "audio": {"input": {"turn_detection": {"type": "server_vad"}}},
            "output_modalities": ["audio"],
            "tools": [delegation.TASK_TOOL, voice.APPROVAL_TOOL],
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
    await tree.coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": "user-1"})
    await tree.coordinator.event(live, {"type": "response.created"})
    await tree.coordinator.event(live, {"type": "response.output_item.added", "item": {"id": "assistant-1", "type": "message", "role": "assistant"}})
    await tree.coordinator.event(live, {"type": "response.output_audio_transcript.done", "item_id": "assistant-1", "transcript": "Generated reply"})
    await tree.coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed", "item_id": "user-1", "transcript": "Hello"})
    await tree.coordinator.event(live, {"type": "conversation.item.input_audio_transcription.completed", "item_id": "user-1", "transcript": "Duplicate"})
    live.phase = "speaking"
    await tree.coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": "user-2"})
    async with tree.factory() as db:
        messages = (await db.scalars(select(Message).where(Message.session_id == tree.session.id).order_by(Message.created_at, Message.id))).all()
        assert [(message.role, message.content, message.generation_status) for message in messages] == [
            ("user", "Hello", "completed"), ("assistant", "Generated reply", "interrupted"), ("user", "", "interrupted"),
        ]
    await tree.coordinator.event(live, {"type": "response.done", "response": {"status": "cancelled"}})
    await tree.coordinator.event(live, {"type": "response.created", "response": {"metadata": {"matoloop_phase": "speech"}}})
    await tree.coordinator.event(live, {"type": "response.output_item.added", "item": {"id": "assistant-2", "type": "message", "role": "assistant"}})
    await tree.coordinator.event(live, {"type": "response.output_audio_transcript.done", "item_id": "assistant-2", "transcript": "Heard reply"})
    await tree.coordinator.event(live, {"type": "response.done", "response": {"status": "completed", "output": []}})
    await tree.coordinator.event(live, {"type": "output_audio_buffer.stopped"})
    await tree.coordinator.interrupt(live)
    await tree.coordinator.event(live, {"type": "response.created"})
    await tree.coordinator.interrupt(live)
    async with tree.factory() as db:
        assert await db.scalar(select(Message.generation_status).where(Message.session_id == tree.session.id, Message.content == "Heard reply")) == "completed"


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
            "type": "session.updated", "session": {"audio": {"input": {"turn_detection": {"type": "server_vad"}}},
                                                "output_modalities": ["audio"],
                                                "tools": [delegation.TASK_TOOL, voice.APPROVAL_TOOL]},
        })))

    socket = SimpleNamespace(
        accept=AsyncMock(), close=AsyncMock(), send_json=AsyncMock(side_effect=send),
        receive_text=asyncio.Event().wait,
    )
    async with asyncio.timeout(1.5):
        await voice_api.control(socket, tree.session.id, UUID(result["connectionId"]))
    assert socket.send_json.call_args_list[-1].args[0]["phase"] == "listening"


async def test_internal_voice_streams_and_interrupts_without_ending_the_chat(voice_db, monkeypatch):
    tree = voice_db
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
    login = SimpleNamespace(user=tree.user, login_id=uuid4(), expires_at=datetime.now(UTC) + timedelta(minutes=1))
    monkeypatch.setattr(voice_api, "_origin_allowed", lambda *_: True)
    monkeypatch.setattr(voice_api, "_browser_login", AsyncMock(return_value=login))
    monkeypatch.setattr(voice_api, "AsyncSessionFactory", tree.factory)
    monkeypatch.setattr(voice_api, "voice_coordinator", tree.coordinator)
    monkeypatch.setattr(internal_voice, "AsyncSessionFactory", tree.factory)
    transcribe = AsyncMock(side_effect=["Erste Frage", "Zweite Frage"])
    monkeypatch.setattr(lemonade, "transcribe_audio", transcribe)
    complete = AsyncMock(return_value=SimpleNamespace(content="Antwort"))
    monkeypatch.setattr(internal_voice.ProviderService, "complete", complete)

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
            say_turn()
            assert await wait_for(lambda value: isinstance(value, bytes)) == b"\x02\x00" * 240
            first = await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "done")
            say_turn()
            await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "clear")
            second = await wait_for(lambda value: isinstance(value, dict) and value.get("audio") == "done")
            text(f"playback_done:{first['playbackId']}")
            text(f"playback_done:{second['playbackId']}")
            await wait_for(lambda value: isinstance(value, dict) and value.get("phase") == "listening")
            text("end")
            await controller
    finally:
        if not controller.done():
            controller.cancel()
            await asyncio.gather(controller, return_exceptions=True)
    assert [call.kwargs["model"] for call in transcribe.await_args_list] == [asr.model_id] * 2
    assert complete.call_count == 2
    assert complete.call_args.kwargs["tools"] == []
    assert complete.call_args.kwargs["pseudonymization_enabled"] is True
    async with tree.factory() as db:
        records = list(await db.scalars(select(Message).where(Message.session_id == tree.session.id).order_by(Message.created_at)))
    assert [(record.content, record.generation_status) for record in records] == [
        ("Erste Frage", "completed"), ("Antwort", "interrupted"),
        ("Zweite Frage", "completed"), ("Antwort", "completed"),
    ]


async def test_voice_tasks_stay_in_chat_are_idempotent_and_do_not_accept_spoken_approval(voice_db):
    tree = voice_db
    live, _ = await begin(tree)
    call = {"name": "agent_task", "call_id": "call-one", "arguments": json.dumps({"action": "delegate", "instruction": "/build Describe this repository."})}
    await tree.coordinator._task(live, call)
    await tree.coordinator._task(live, call)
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
    await tree.coordinator._task(live, {
        "name": "agent_task", "call_id": "spoken-yes",
        "arguments": json.dumps({"action": "correct", "task_id": str(task.id), "instruction": "Yes, approve it."}),
    })
    outputs = [json.loads(call.args[0]["item"]["output"]) for call in tree.socket.send_json.call_args_list if call.args[0].get("item", {}).get("type") == "function_call_output"]
    assert outputs[-1]["requiresUi"] is True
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
    async with live.task_lock:
        pass
    await tree.coordinator._announce(live)
    announcements = [call.args[0]["item"] for call in tree.socket.send_json.call_args_list
                     if call.args[0].get("item", {}).get("type") == "message"]
    assert str(task.id) in announcements[-1]["content"][0]["text"]


async def _await_voice_approval_announcement(live):
    live.result_check_pending = True
    live.result_wakeup.set()
    async with asyncio.timeout(3):
        while live.speech_request is None or live.speech_request.origin != "approval":
            await asyncio.sleep(.01)


@pytest.mark.parametrize("voice_db", [TrustLevel.PRIVATE], indirect=True)
async def test_voice_approval_model_tool_can_explain_but_not_approve(
    voice_db, monkeypatch
):
    tree = voice_db
    live, _ = await begin(tree)
    async with tree.factory() as db:
        run = AgentRun(session_id=tree.session.id, status="waiting_approval")
        db.add(run)
        await db.flush()
        task = VoiceDelegation(
            user_id=tree.user.id,
            source_session_id=tree.session.id,
            work_session_id=tree.session.id,
            run_id=run.id,
            status="waiting_approval",
        )
        approval = ApprovalRequest(
            user_id=tree.user.id,
            session_id=tree.session.id,
            run_id=run.id,
            request_type="agent_action",
            action_kind="read_file",
            risk_level="medium",
            title="Seite erstellen?",
            reason="Ich lege das Rezept „Einfacher Rührteig“ im Buch „Backen“ an.",
            summary="Der Agent möchte eine Seite in diesem Buch erstellen.",
            capability="knowledge.write",
            resource_type="integration_operation",
            resource_scope="book:21",
            payload={"resourceDisplay": "book:21 · Wissensdatenbank BookStack"},
            available_decisions=["allow_once", "deny"],
        )
        db.add_all([task, approval])
        await db.commit()
        task_id, approval_id = task.id, approval.id
    await _await_voice_approval_announcement(live)
    host_requests = [
        call.args[0]["item"]["content"][0]["text"]
        for call in tree.socket.send_json.call_args_list
        if call.args[0].get("item", {}).get("type") == "message"
        and "Host approval request" in call.args[0]["item"]["content"][0].get("text", "")
    ]
    assert len(host_requests) == 1
    announced = json.loads(host_requests[0].split("\n", 1)[1])
    assert announced["actionSummary"] == "Ich lege das Rezept „Einfacher Rührteig“ im Buch „Backen“ an."
    assert announced["reason"] == "Ich lege das Rezept „Einfacher Rührteig“ im Buch „Backen“ an."

    decide = AsyncMock()
    monkeypatch.setattr(voice_approvals, "decide_agent_action", decide)
    for action in ("approve", "explain"):
        await tree.coordinator._task(live, {
            "name": "voice_approval",
            "call_id": f"approval-{action}",
            "arguments": json.dumps({
                "action": action, "task_id": str(task_id), "approval_id": str(approval_id),
            }),
        })
    outputs = [
        json.loads(call.args[0]["item"]["output"])
        for call in tree.socket.send_json.call_args_list
        if call.args[0].get("item", {}).get("type") == "function_call_output"
    ]
    assert outputs[0]["error"]["code"] == "tool.invalidArguments"
    assert outputs[1]["status"] == "pending" and "details" in outputs[1]
    decide.assert_not_awaited()


async def test_accepted_task_suppresses_second_start_acknowledgement():
    live = voice.LiveConnection(
        id=uuid4(), session_id=uuid4(), user_id=uuid4(), model_id=uuid4(),
        endpoint=transport.RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        api_key="secret", binding="", instructions="", history=[], protector=None,
        trust=TrustLevel.PRIVATE, model_name="voice", tools_enabled=True,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    live.turn_audio_started = True
    coordinator = voice.VoiceCoordinator()
    coordinator._resume_response = AsyncMock()
    coordinator._task = AsyncMock(side_effect=lambda *_: setattr(
        live, "suppress_tool_response", True
    ))
    live.batches.put_nowait([{"name": "agent_task", "call_id": "call-one"}])

    dispatcher = asyncio.create_task(coordinator._dispatch(live))
    try:
        for _ in range(100):
            if coordinator._resume_response.await_count:
                break
            await asyncio.sleep(.01)
        assert live.tool_response_pending is False
        coordinator._resume_response.assert_awaited_once()
    finally:
        dispatcher.cancel()
        await asyncio.gather(dispatcher, return_exceptions=True)


@pytest.mark.parametrize("voice_db", [TrustLevel.PRIVATE], indirect=True)
@pytest.mark.parametrize(("answer", "expected"), [
    ("Sagen wir mal ja.", "allow_once"),
    ("Nein, nicht erlauben.", "deny"),
])
async def test_spoken_approval_uses_host_decision_without_model_tool(
    voice_db, monkeypatch, answer, expected,
):
    tree = voice_db
    live, _ = await begin(tree)
    async with tree.factory() as db:
        run = AgentRun(session_id=tree.session.id, status="waiting_approval")
        db.add(run)
        await db.flush()
        task = VoiceDelegation(
            user_id=tree.user.id,
            source_session_id=tree.session.id,
            work_session_id=tree.session.id,
            run_id=run.id,
            status="waiting_approval",
        )
        approval = ApprovalRequest(
            user_id=tree.user.id,
            session_id=tree.session.id,
            run_id=run.id,
            request_type="agent_action",
            action_kind="integration_operation",
            risk_level="medium",
            title="Seite erstellen?",
            reason="Ich speichere das Rezept „Einfacher Teig“ im Rezeptbuch „Backen“.",
            summary="Der Agent möchte eine Seite in diesem Buch erstellen.",
            capability="knowledge.write",
            resource_type="integration_operation",
            resource_scope="book:21",
            payload={"sensitiveAccess": False},
            available_decisions=["allow_once", "deny"],
        )
        db.add_all([task, approval])
        await db.commit()
        approval_id = approval.id
    await _await_voice_approval_announcement(live)
    live.response_active = True

    async def decide(db, current, decision):
        assert current.id == approval_id and decision == expected
        current.status = "denied" if decision == "deny" else "approved"
        current.decision = decision
        current.resolved_at = datetime.now(UTC)
        await db.commit()
        return {"status": current.status, "decision": decision}

    monkeypatch.setattr(voice_approvals, "decide_agent_action", decide)
    await tree.coordinator._transcript(
        live, "spoken-details", "Gib mir mehr Informationen dazu.", "user"
    )
    assert live.active_voice_approval is not None
    assert live.pending_approval_result is not None
    assert '"details": "Freigabe erforderlich' in live.pending_approval_result
    live.pending_approval_result = None
    live.response_active = True
    await tree.coordinator._transcript(
        live, "spoken-approval", answer, "user"
    )
    assert live.active_voice_approval is None
    assert live.pending_approval_result is not None
    assert json.loads(live.pending_approval_result)["decision"] == expected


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
        await tree.coordinator.event(live, {"type": "output_audio_buffer.stopped"})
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
        api_key="secret", binding="", instructions="", history=[], protector=None,
        trust=TrustLevel.PRIVATE, model_name="voice", tools_enabled=True,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    live.phase = "listening"
    coordinator = voice.VoiceCoordinator()
    coordinator.validate = AsyncMock()
    coordinator._task_result = AsyncMock(return_value={"result": "Completed"})
    coordinator._interrupt = AsyncMock()
    coordinator._mark_interrupted = AsyncMock()
    return coordinator, live, tasks


@pytest.mark.parametrize("blocked_event", [
    "conversation.item.create", "response.create", "response.create-user-response", "playback",
])
async def test_user_speech_during_announcement_does_not_replay_result(monkeypatch, blocked_event):
    coordinator, live, tasks = _result_announcement_setup(monkeypatch, 1)
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(event):
        if event["type"] == blocked_event.removesuffix("-user-response"):
            entered.set()
            await release.wait()

    live.socket.send_json.side_effect = send
    sending = asyncio.create_task(coordinator._announce(live))
    if blocked_event == "playback":
        await sending
        await coordinator.event(live, {"type": "response.created", "response": {
            "id": "result", "metadata": {"matoloop_phase": "speech"},
        }})
        await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "result"})
    else:
        await asyncio.wait_for(entered.wait(), 2)
    await coordinator.event(live, {"type": "input_audio_buffer.speech_started"})
    if blocked_event == "response.create-user-response":
        await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
        await coordinator.event(live, {"type": "response.created", "response": {"id": "user-response"}})
    release.set()
    await sending
    if blocked_event in {"response.create", "playback"}:
        await coordinator.event(live, {"type": "response.done", "response": {"status": "cancelled"}})
    sent = [call.args[0]["type"] for call in live.socket.send_json.await_args_list]
    if blocked_event != "response.create-user-response":
        await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
        await coordinator.event(live, {"type": "response.created", "response": {"id": "user-response"}})
    await coordinator.event(live, {"type": "response.done", "response": {"status": "completed", "output": []}})
    message_count = sum(call.args[0]["type"] == "conversation.item.create"
                        for call in live.socket.send_json.await_args_list)
    await coordinator._announce(live)
    assert (
        tasks[0].id in live.notified_tasks
        and tasks[0].announced
        and sum(call.args[0]["type"] == "conversation.item.create"
                for call in live.socket.send_json.await_args_list) == message_count
        and (blocked_event != "conversation.item.create" or "response.create" not in sent)
        and (blocked_event != "response.create" or "response.cancel" in sent)
        and (blocked_event != "response.create-user-response" or "response.cancel" not in sent)
    )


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
        await coordinator.event(live, {"type": "response.created", "response": {
            "id": "first", "metadata": {"matoloop_phase": "speech"},
        }})
        await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "first"})
        await coordinator.event(live, {"type": "response.done", "response": {"status": "completed", "output": []}})
        await coordinator.event(live, {"type": "output_audio_buffer.stopped", "response_id": "first"})
        await asyncio.wait_for(wait_for_response(2), 2)
        assert live.notified_tasks == {tasks[0].id, tasks[1].id} and live.announcement.task_id == tasks[1].id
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
    await tree.coordinator._task(live, {
        "name": "agent_task", "call_id": "rejected-start",
        "arguments": json.dumps({"action": "delegate", "instruction": "Search the web."}),
    })
    monkeypatch.setattr(delegation.service, "start_message", start)
    await tree.coordinator._task(live, {
        "name": "agent_task", "call_id": "retry-start",
        "arguments": json.dumps({"action": "delegate", "instruction": "Search the web."}),
    })
    output = json.loads(tree.socket.send_json.call_args.args[0]["item"]["output"])
    assert output.get("error", {}).get("code") == ("voice.taskBusy" if admitted else None)


async def test_voice_correction_rechecks_ui_wait_after_revalidation(voice_db):
    tree = voice_db
    live, _ = await begin(tree)
    await tree.coordinator._task(live, {
        "name": "agent_task", "call_id": "start",
        "arguments": json.dumps({"action": "delegate", "instruction": "Inspect the repository."}),
    })
    async with tree.factory() as db:
        task = await db.scalar(select(VoiceDelegation))
        run = await db.get(AgentRun, task.run_id)
        run.status = "running"
        await db.commit()

        async def revalidate(_db):
            async with tree.factory() as other:
                current = await other.get(AgentRun, run.id)
                current.status = "waiting_input"
                await other.commit()

        result = await delegation.perform(
            db, await db.get(VoiceConnection, live.id), "correction",
            delegation.TaskArguments(action="correct", task_id=str(task.id), instruction="Yes, do that."),
            revalidate=revalidate,
        )
        assert result.get("requiresUi") is True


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
async def test_completed_status_delivers_the_answer_before_reconciliation(voice_db, trust, protected, expected):
    tree = voice_db
    live, _ = await begin(tree)
    assert live.result_worker is not None
    live.result_worker.cancel()
    await asyncio.gather(live.result_worker, return_exceptions=True)
    if protected:
        live.protector = SimpleNamespace(
            restore_value=lambda value: value,
            protect_text=lambda text: text.replace("Fresh search finding", "<protected finding>"),
        )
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
    await tree.coordinator._task(live, {
        "name": "agent_task", "call_id": "completed-status",
        "arguments": json.dumps({"action": "status", "task_id": str(task.id)}),
    })
    output = next(
        json.loads(item["output"])
        for call in tree.socket.send_json.await_args_list
        if (item := call.args[0].get("item", {})).get("call_id") == "completed-status"
    )
    assert output["result"] == expected
    async with tree.factory() as db:
        await delegation.reconcile(db)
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
    assert await voice.VoiceCoordinator()._task_result(db, live, task) == {"resultUnavailable": True}


async def test_cancelled_responses_never_dispatch_partial_function_calls():
    coordinator = voice.VoiceCoordinator()
    coordinator._mark_interrupted = AsyncMock()
    coordinator._task = AsyncMock()
    live = SimpleNamespace(response_active=True, response_is_continuation=False, output_item=None,
                           user_speaking=False, audio_buffer_pending=False, announcement=None,
                           tool_response_pending=False, result_check_pending=False,
                           task_lock=asyncio.Lock(), batches=asyncio.Queue(), pending_approval_result=None)
    await coordinator.event(live, {"type": "response.output_item.done", "item": {
        "type": "function_call", "status": "incomplete", "name": "agent_task", "arguments": "{}",
    }})
    await coordinator.event(live, {"type": "response.done", "response": {
        "status": "cancelled", "output": [{"type": "function_call", "name": "agent_task", "arguments": "{}"}],
    }})
    coordinator._task.assert_not_called()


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


async def test_slow_task_dispatch_does_not_block_speech_events():
    coordinator = voice.VoiceCoordinator()
    entered, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def task(*_args):
        entered.set()
        await release.wait()
        completed.set()

    coordinator._task = AsyncMock(side_effect=task)
    coordinator._interrupt = AsyncMock()
    coordinator._item = AsyncMock()
    live = SimpleNamespace(
        response_active=True, response_is_continuation=False, tool_response_pending=False, queued_call_ids=set(),
        batches=asyncio.Queue(), task_lock=asyncio.Lock(), user_speaking=False,
        phase="thinking", instructions="", send=AsyncMock(), diagnostic=Mock(),
        turn_id=None, speech_stopped_at=None, response_started_at=None, audio_buffer_pending=False,
        result_check_pending=False, announcement=None, pending_approval_result=None, suppress_tool_response=False,
    )
    call = {"type": "function_call", "status": "completed", "name": "agent_task", "call_id": "early-call", "arguments": "{}"}
    await coordinator.event(live, {"type": "response.output_item.done", "item": call})
    dispatch = asyncio.create_task(coordinator._dispatch(live))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        await coordinator.event(live, {"type": "input_audio_buffer.speech_started", "item_id": "new-utterance"})
        coordinator._item.assert_awaited_once_with(live, "new-utterance", "user")
        await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
        await coordinator.event(live, {"type": "response.done", "response": {
            "status": "completed", "output": [call],
        }})
        responses_before_admission = live.send.await_count
        release.set()
        await asyncio.wait_for(completed.wait(), 1)
        speech = live.send.await_args.args[0]["response"]
        assert (coordinator._task.await_count, responses_before_admission, {
            key: speech[key] for key in ("output_modalities", "tools", "tool_choice")
        }) == (1, 0, {"output_modalities": ["audio"], "tools": [], "tool_choice": "none"})
    finally:
        dispatch.cancel()
        await asyncio.gather(dispatch, return_exceptions=True)


async def test_direct_answers_are_persisted_without_a_second_response():
    coordinator = voice.VoiceCoordinator()
    coordinator._item = AsyncMock()
    live = SimpleNamespace(
        response_active=True, response_is_continuation=False, tool_response_pending=False,
        task_lock=asyncio.Lock(), batches=asyncio.Queue(), user_speaking=False,
        phase="thinking", instructions="", send=AsyncMock(), diagnostic=Mock(),
        turn_id=None, speech_stopped_at=None, audio_buffer_pending=False, result_check_pending=False,
        announcement=None, pending_approval_result=None,
    )
    await coordinator.event(live, {"type": "response.created", "response": {"metadata": None}})
    await coordinator.event(live, {"type": "response.output_item.added", "item": {
        "type": "message", "role": "assistant", "id": "spoken",
    }})
    await coordinator.event(live, {"type": "response.done", "response": {
        "status": "completed", "output": [],
    }})
    coordinator._item.assert_awaited_once_with(live, "spoken", "assistant")
    live.send.assert_not_awaited()


@pytest.mark.parametrize(("audio_first", "cancelled"), [
    (True, False),
    (False, False),
    (True, True),
])
async def test_direct_tool_dispatch_waits_for_audio_buffer(audio_first, cancelled, monkeypatch):
    coordinator = voice.VoiceCoordinator()
    monkeypatch.setattr(voice, "schedule_diagnostic_event", Mock())
    dispatched = asyncio.Event()

    async def task(*_args):
        dispatched.set()

    coordinator._task = AsyncMock(side_effect=task)
    live = voice.LiveConnection(
        id=uuid4(), session_id=uuid4(), user_id=uuid4(), model_id=uuid4(),
        endpoint=transport.RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        api_key="secret", binding="", instructions="", history=[], protector=None,
        trust=TrustLevel.PRIVATE, model_name="voice", tools_enabled=True,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    call = {"type": "function_call", "status": "completed", "name": "agent_task", "call_id": "call", "arguments": "{}"}
    audio = {"type": "response.content_part.added", "response_id": "response", "part": {"type": "audio"}}
    tool = {"type": "response.output_item.done", "item": call}
    await coordinator.event(live, {"type": "response.created", "response": {"id": "response"}})
    for event in ([audio, tool] if audio_first else [tool, audio]):
        await coordinator.event(live, event)
    dispatch = asyncio.create_task(coordinator._dispatch(live))
    try:
        await asyncio.wait_for(dispatched.wait(), 1)
        status = "cancelled" if cancelled else "completed"
        done = {"type": "response.done", "response": {"status": status, "output": [call]}}
        if not cancelled:
            await coordinator.event(live, done)
        await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "response"})
        live.socket.send_json.assert_not_awaited()
        if cancelled:
            await coordinator.event(live, {"type": "output_audio_buffer.cleared", "response_id": "response"})
            await coordinator.event(live, done)
        else:
            await coordinator.event(live, {"type": "output_audio_buffer.stopped", "response_id": "response"})
        assert coordinator._task.await_count == 1 and live.socket.send_json.await_count == 1
    finally:
        dispatch.cancel()
        await asyncio.gather(dispatch, return_exceptions=True)


async def test_tool_free_speech_rejects_function_calls():
    coordinator = voice.VoiceCoordinator()
    live = SimpleNamespace(response_is_continuation=True, queued_call_ids=set())
    with pytest.raises(SessionServiceError, match="voice.protocolError"):
        coordinator._queue_calls(live, [{"call_id": "unexpected"}])


async def test_interrupted_response_only_dispatches_confirmed_calls():
    coordinator = voice.VoiceCoordinator()
    coordinator._mark_interrupted = AsyncMock()
    live = SimpleNamespace(
        response_is_continuation=False, queued_call_ids=set(), batches=asyncio.Queue(),
        response_active=True, response_started_at=None, speech_request=None,
        user_speaking=True, audio_buffer_pending=True, audio_buffer_response_id="response", output_item=None,
        announcement=None,
    )
    confirmed = {"type": "function_call", "status": "completed", "call_id": "confirmed"}
    await coordinator.event(live, {"type": "response.output_item.done", "item": confirmed})
    await coordinator.event(live, {"type": "response.done", "response": {
        "status": "cancelled", "output": [confirmed, {"type": "function_call", "call_id": "partial"}],
    }})
    assert live.queued_call_ids == {"confirmed"} and not live.audio_buffer_pending


async def test_voice_diagnostics_measure_direct_response_and_audio_without_content(monkeypatch):
    clock = Mock(return_value=10.0)
    record = Mock()
    monkeypatch.setattr(voice, "time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(voice, "schedule_diagnostic_event", record)
    coordinator = voice.VoiceCoordinator()
    coordinator._interrupt = AsyncMock()
    live = voice.LiveConnection(
        id=uuid4(), session_id=uuid4(), user_id=uuid4(), model_id=uuid4(),
        endpoint=transport.RealtimeEndpoint("https://voice.example/v1", "openai-realtime"),
        api_key="secret", binding="", instructions="", history=[], protector=None,
        trust=TrustLevel.PRIVATE, model_name="voice", tools_enabled=True,
        socket=SimpleNamespace(closed=False, send_json=AsyncMock()),
    )
    await coordinator.event(live, {"type": "input_audio_buffer.speech_started"})
    await coordinator.event(live, {"type": "input_audio_buffer.speech_stopped"})
    clock.return_value = 10.2
    await coordinator.event(live, {"type": "response.created", "response": {
        "id": "current",
    }})
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "previous"})
    clock.return_value = 10.7
    await coordinator.event(live, {"type": "output_audio_buffer.started", "response_id": "current"})
    clock.return_value = 11.2
    await coordinator.event(live, {"type": "response.done", "response": {
        "status": "completed", "output": [{"type": "message", "content": [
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
            "responseCreatedToAudioMs": 500, "speechStoppedToAudioMs": 700,
        },
        "connection": live.id,
        "recorded_text": False,
    }


async def test_public_voice_context_includes_own_private_history(monkeypatch):
    from mato_loop_backend.voice import context

    db = AsyncMock()
    db.scalar.return_value = None
    db.scalars.return_value.all = Mock(return_value=[
        Message(role="user", content="Private detail", trust_level="private"),
        Message(role="user", content="Public detail", trust_level="public"),
    ])
    monkeypatch.setattr(context, "load_agent_profile", AsyncMock(return_value=AgentProfile(name="Voice", instructions="Keep restrictions.")))
    monkeypatch.setattr(context, "load_effective_agent_identity", AsyncMock(return_value=SimpleNamespace(persona=SimpleNamespace(instructions=""))))
    _, history = await context.project_context(
        db, ChatSession(id=uuid4(), user_id=uuid4()), ModelConfig(provider_id=uuid4(), model_id="voice"),
        None,
    )
    assert history == [{"role": "user", "content": "Public detail"}, {"role": "user", "content": "Private detail"}]


async def test_public_voice_gets_checkpoint_and_own_maintained_context(voice_db):
    from mato_loop_backend.voice.context import project_context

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
        instructions, history = await project_context(db, source, tree.model, None)
        assert "private-token" in instructions and "private-token" in str(history)
        assert "maintained-token" in instructions

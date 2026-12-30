import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import mato_loop_backend.agent.loop as mock_agent_loop
import mato_loop_backend.agent.runtime as mock_agent_runtime
import mato_loop_backend.agent.summarization as mock_agent_summarization
import mato_loop_backend.agent.titles as mock_agent_titles
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import (
    COMPACTION_HEADINGS,
    ContextError,
    compaction_messages,
    estimate_tokens,
)
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.agent.title_generation import (
    generated_session_title as _generated_session_title,
)
from mato_loop_backend.agent.title_generation import (
    initial_session_title,
    initial_title_output_budget,
    repair_title_output_budget,
    title_input,
)
from mato_loop_backend.events import run_events
from mato_loop_backend.models import ChatSession, Message, MessageAttachment, TitleGenerationStatus
from mato_loop_backend.providers import service as service_module
from mato_loop_backend.providers.base import ProviderError, ProviderResult, PublicReasoning
from mato_loop_backend.providers.openai_compatible import _chat_body
from mato_loop_backend.providers.output_budget import allocate_output_tokens, guarded_input_tokens
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings import (
    AgentRuntimeSettings,
    AiProviderSettings,
    AiSettings,
    SettingsStore,
)
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelConfig,
    ModelDefaults,
    ModelDefaultsSettings,
)

_VALID_SUMMARY = "\n\n".join(f"## {heading}\nNone" for heading in COMPACTION_HEADINGS)


@pytest.fixture(autouse=True)
def model_defaults(monkeypatch):
    async def load_optional(db, settings_type, **_kwargs):
        if settings_type is not ModelDefaultsSettings:
            return None
        ai = await SettingsStore.load(db, AiProviderSettings)
        return ModelDefaultsSettings(**ai.model_dump(include=set(ModelDefaults.model_fields)))

    monkeypatch.setattr(SettingsStore, "load_optional", load_optional)


@pytest.fixture
def compaction_db(monkeypatch):
    db = AsyncMock(spec=AsyncSession)
    db.__aenter__.return_value = db

    async def close(*_args):
        await db.close()

    db.__aexit__.side_effect = close
    def _mock_value():
        return db
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    return db


@pytest.mark.parametrize(
    ("manual", "discovered", "expected"),
    [(None, None, 512), (128, None, 128), (None, 64, 64), (128, 64, 64)],
)
@pytest.mark.parametrize("request_timeout", [10, 300])
async def test_compaction_uses_global_model_before_session_model(
    monkeypatch, compaction_db, manual, discovered, expected, request_timeout,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    compaction = ModelConfig(
        provider_id=provider.id, model_id="compact",
        max_output_tokens=manual, discovered_max_output_tokens=discovered,
    )
    settings = AiSettings(
        providers=[provider],
        models=[active, compaction],
        compaction_model_id=compaction.id,
    )
    complete = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY))
    monkeypatch.setattr(ProviderService, "complete", complete)
    timeout = Mock(wraps=asyncio.timeout)
    monkeypatch.setattr(asyncio, "timeout", timeout)

    result = await AgentRuntime._summarize(
        "USER: Test",
        512,
        ai_settings=settings,
        active_model=active,
        runtime_settings=AgentRuntimeSettings(request_timeout_seconds=request_timeout),
    )

    assert result.content == _VALID_SUMMARY
    assert result.is_fallback is False
    assert result.model_config_id == compaction.id
    assert complete.await_args.args == (compaction_db,)
    compaction_db.close.assert_awaited_once()
    timeout.assert_not_called()
    assert complete.await_args.kwargs["timeout"] == request_timeout
    assert complete.await_args.kwargs["model"] is compaction
    assert complete.await_args.kwargs["tools"] == []
    assert complete.await_args.kwargs["max_output_tokens"] == expected
    assert complete.await_args.kwargs["reserved_output_tokens"] == min(256, expected)
    assert "estimated_input_tokens" not in complete.await_args.kwargs


async def test_compaction_fit_includes_system_message_and_envelope(monkeypatch, compaction_db) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    source = "USER: Test"
    output_tokens = 128
    prompt_tokens = estimate_tokens(compaction_messages(source)[1]["content"], 4)
    compaction = ModelConfig(
        provider_id=provider.id, model_id="compact", max_output_tokens=None,
        context_window_tokens=prompt_tokens + output_tokens, characters_per_token=4,
    )
    active = ModelConfig(provider_id=provider.id, model_id="agent", max_output_tokens=None)
    complete = AsyncMock(wraps=ProviderService.complete)
    transport = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(ProviderService, "complete", complete)

    result = await AgentRuntime._summarize(
        source, output_tokens,
        ai_settings=AiSettings(
            providers=[provider], models=[active, compaction], compaction_model_id=compaction.id,
        ),
        active_model=active, runtime_settings=AgentRuntimeSettings(safety_reserve_tokens=0),
    )

    assert result.model_config_id == active.id
    assert complete.await_count == 2
    transport.assert_awaited_once()
    assert complete.await_args.kwargs["model"] is active


@pytest.mark.parametrize(("headroom", "output_tokens"), [(-1, 7), (0, 7), (-1, 4_096), (1_000, 4_096)])
async def test_compaction_candidate_fit_includes_shared_slack(
    monkeypatch, compaction_db, headroom, output_tokens,
):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    source = "x" * 1000
    compaction = ModelConfig(
        provider_id=provider.id, model_id="compact", characters_per_token=4,
    )
    prepared = await ProviderService.prepare_request(
        provider=provider, model=compaction, messages=compaction_messages(source), tools=[],
    )
    raw_estimate = prepared.estimated_input_tokens
    reserve = min(256, output_tokens)
    compaction.context_window_tokens = (
        guarded_input_tokens(raw_estimate) + reserve + 4096 + headroom
    )
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    complete = AsyncMock(wraps=ProviderService.complete)
    transport = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(ProviderService, "complete", complete)
    result = await AgentRuntime._summarize(
        source, output_tokens,
        ai_settings=AiSettings(
            providers=[provider], models=[active, compaction], compaction_model_id=compaction.id,
        ),
        active_model=active, runtime_settings=AgentRuntimeSettings(),
    )
    assert result.model_config_id == (compaction.id if headroom >= 0 else active.id)
    assert complete.await_count == (1 if headroom >= 0 else 2)
    transport.assert_awaited_once()
    request = complete.await_args.kwargs
    assert "estimated_input_tokens" not in request
    assert allocate_output_tokens(
        request["model"], raw_estimate,
        requested=request["max_output_tokens"],
        reserved_output_tokens=request["reserved_output_tokens"],
        safety_reserve_tokens=request["safety_reserve_tokens"],
    ) == (min(output_tokens, reserve + headroom) if headroom >= 0 else output_tokens)


async def test_compaction_falls_back_to_active_model_after_specialist_failure(
    monkeypatch, compaction_db,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    compaction = ModelConfig(provider_id=provider.id, model_id="compact")
    settings = AiSettings(
        providers=[provider],
        models=[active, compaction],
        compaction_model_id=compaction.id,
    )
    complete = AsyncMock(
        side_effect=[RuntimeError("kaputt"), ProviderResult(content=_VALID_SUMMARY)]
    )
    monkeypatch.setattr(ProviderService, "complete", complete)

    result = await AgentRuntime._summarize(
        "USER: Test",
        512,
        ai_settings=settings,
        active_model=active,
        runtime_settings=AgentRuntimeSettings(),
    )

    assert result.model_config_id == active.id
    compaction_db.rollback.assert_awaited_once()
    assert result.is_fallback is False
    assert [call.kwargs["model"] for call in complete.await_args_list] == [
        compaction,
        active,
    ]


async def test_compaction_sends_adaptive_output_budget_and_rejects_truncation(monkeypatch, compaction_db):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="compact", context_window_tokens=100_000)
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    transport = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY, finish_reason="length"))
    monkeypatch.setattr(service_module, "chat_completions", transport)

    with pytest.raises(ContextError) as error:
        await AgentRuntime._summarize(
            "USER: Test", 40_000,
            ai_settings=AiSettings(providers=[provider], models=[active, model], compaction_model_id=model.id),
            active_model=active,
            runtime_settings=AgentRuntimeSettings(),
        )

    assert error.value.code == "agent.compactionFailed"
    transport.assert_awaited_once()
    assert transport.await_args.kwargs["request"].max_output_tokens == 32_000


async def test_compaction_streams_visible_output_and_resets_failed_candidate(
    monkeypatch, compaction_db,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    compaction = ModelConfig(provider_id=provider.id, model_id="compact")
    settings = AiSettings(
        providers=[provider],
        models=[active, compaction],
        compaction_model_id=compaction.id,
    )
    calls = 0

    async def complete(_db, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            await kwargs["on_delta"]("Discarded draft")
            raise RuntimeError("failed candidate")
        await kwargs["on_delta"](_VALID_SUMMARY[:20])
        await kwargs["on_delta"](_VALID_SUMMARY[20:])
        return ProviderResult(content=_VALID_SUMMARY)

    monkeypatch.setattr(ProviderService, "complete", complete)
    updates = []

    async def on_update(content, is_fallback):
        updates.append((content, is_fallback))

    result = await AgentRuntime._summarize(
        "USER: Test",
        512,
        ai_settings=settings,
        active_model=active,
        runtime_settings=AgentRuntimeSettings(),
        on_update=on_update,
    )

    assert result.model_config_id == active.id
    assert ("Discarded draft", False) in updates
    discarded_index = updates.index(("Discarded draft", False))
    assert ("", False) in updates[discarded_index + 1 :]
    assert updates[-1] == (_VALID_SUMMARY, False)


@pytest.mark.parametrize("background", [False, True])
async def test_compaction_never_publishes_split_handles(monkeypatch, compaction_db, background):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    active = ModelConfig(provider_id=provider.id, model_id="chat")
    helper = ModelConfig(provider_id=provider.id, model_id="helper")
    handle, bare = f"session-secret:{uuid4()}", str(uuid4())
    known = ContextManager.summary_references({bare}, [Message(role="tool", content=handle)])
    echo = f"{handle} {bare} {handle.split(':')[1].upper()}"
    updates = AsyncMock()

    async def complete(_db, **kwargs):
        assert kwargs["model"].id == helper.id and handle not in str(kwargs["messages"]) and bare not in str(kwargs["messages"])
        for character in echo:
            await kwargs["on_delta"](character)
        return ProviderResult(content=_VALID_SUMMARY + "\n" + echo)

    monkeypatch.setattr(ProviderService, "complete", complete)
    result = await AgentRuntime._summarize(
        echo, 512, active_model=active, runtime_settings=AgentRuntimeSettings(), live_refs=known,
        ai_settings=AiSettings(providers=[provider], models=[active, helper], compaction_model_id=helper.id),
        prefixes=(Mock(side_effect=AssertionError("Wrong destination")),), on_update=updates, background=background,
    )
    assert result.content.endswith("[Redacted] [Redacted] [Redacted]")
    assert all(not any(value in call.args[0].lower() for value in ("session-secret:", bare[:8], handle.split(':')[1][:8]))
               for call in updates.await_args_list)


async def test_background_compaction_rechecks_run_handle_at_send(monkeypatch, compaction_db):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
                                 config={"base_url": "https://local.test/v1"})
    model = ModelConfig(provider_id=provider.id, model_id="test")
    owner, session, run, key = uuid4(), uuid4(), uuid4(), uuid4()
    ref = f"run-secret:{key}"
    active = {key}
    chat = await ProviderService.prepare_request(
        provider=provider, model=model, tools=[], chat=True, run_id=run, live_refs={ref},
        messages=[{"role": "user", "content": ref}],
    )
    receipts = chat.delivered_references(_chat_body(chat.request), owner, session)
    sent = []

    async def transport(request, **_):
        body = _chat_body(request)
        if request.observe_body:
            active.clear()  # The worker prepared a valid prefix, then the originating run ended.
            await request.observe_body(body)
        sent.append(body)
        return ProviderResult(content=_VALID_SUMMARY)

    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    result = await AgentRuntime._summarize(
        "Safe excerpt", 512, ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
        runtime_settings=AgentRuntimeSettings(), user_id=owner, session_id=session, run_id=run,
        background=True, run_reference_ids=active, live_refs=frozenset({ref}),
        prefixes=(lambda reminder: chat.for_compaction(1, set(), reminder, owner=owner, session=session, receipts=receipts),),
    )
    assert not active and result.prefix_skip_reason == "references-changed"
    assert len(sent) == 1 and "Safe excerpt" in str(sent) and ref not in str(sent)


async def test_compaction_disables_optional_reasoning(monkeypatch, compaction_db) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="halogen-qwen3.8-flash-next",
        discovery_metadata={"reasoning_efforts": ["low", "high"], "default_reasoning_effort": "high"},
    )
    settings = AiSettings(providers=[provider], models=[model])
    transport = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY))
    monkeypatch.setattr(service_module, "chat_completions", transport)

    await AgentRuntime._summarize(
        "USER: Test",
        512,
        ai_settings=settings,
        active_model=model,
        runtime_settings=AgentRuntimeSettings(),
    )

    body = _chat_body(transport.await_args.kwargs["request"])
    assert body["chat_template_kwargs"]["enable_thinking"] is False


@pytest.mark.parametrize(
    "response",
    [
        ProviderResult(reasoning=PublicReasoning("Only reasoning")),
        ProviderResult(content=_VALID_SUMMARY.removesuffix("None")),
    ],
    ids=["empty", "empty-section"],
)
async def test_compaction_rejects_invalid_output_after_one_reminder(
    monkeypatch, compaction_db, response,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="compact")
    complete = AsyncMock(return_value=response)
    monkeypatch.setattr(ProviderService, "complete", complete)

    with pytest.raises(ContextError) as error:
        await AgentRuntime._summarize(
            "USER: Test", 512,
            ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
            runtime_settings=AgentRuntimeSettings(),
        )

    assert error.value.code == "agent.compactionFailed"
    assert complete.await_count == 2
    messages = complete.await_args.kwargs["messages"]
    assert messages[:-1] == complete.await_args_list[0].kwargs["messages"]
    assert messages[-1]["role"] == "user" and messages[-1]["content"].strip()


@pytest.mark.parametrize("measured,expected", [(219_781, "recent"), (246_000, "older")])
async def test_compaction_fits_measured_history_before_shortening(monkeypatch, compaction_db, measured, expected):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
                                 config={"base_url": "https://local.test/v1"})
    model = ModelConfig(provider_id=provider.id, model_id="compact", context_window_tokens=262_144, characters_per_token=1)
    chat = await ProviderService.prepare_request(provider=provider, model=model, tools=[], chat=True, messages=[
        {"role": "user", "content": "older", "source_message_id": "1"},
        {"role": "assistant", "content": "recent", "source_message_id": "2"},
    ])
    sample = service_module.ChatUsageSample.record(chat.usage_history, chat.estimated_input_tokens, measured)
    transport = AsyncMock(return_value=ProviderResult(content=_VALID_SUMMARY))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    await AgentRuntime._summarize(
        "text fallback", 32_000, ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
        runtime_settings=AgentRuntimeSettings(), prefixes=(
            lambda reminder: chat.for_compaction(2, set(), reminder, sample=sample),
            lambda reminder: chat.for_compaction(1, set(), reminder, sample=sample),
        ),
    )
    assert transport.await_args.kwargs["request"].messages[-2]["content"] == expected


async def test_compaction_refits_overflow_from_original_size(monkeypatch, compaction_db):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="compact", context_window_tokens=200_000, characters_per_token=1)
    overflow = ProviderError("Too long", code="agent.contextWindowExceeded", status_code=400)
    complete = AsyncMock(side_effect=[overflow] * 5 + [ProviderResult(content=_VALID_SUMMARY)])
    monkeypatch.setattr(ProviderService, "complete", complete)
    report = Mock()
    monkeypatch.setattr(mock_agent_summarization, "schedule_diagnostic_event", report)
    chat = await ProviderService.prepare_request(provider=provider, model=model, tools=[], chat=True,
                                                 messages=[{"role": "system", "content": "Prefix"}])
    await AgentRuntime._summarize(
        lambda size: "x" * min(size, 100_000), 512, prefixes=(lambda reminder: chat.for_compaction(1, set(), reminder),),
        diagnostics=True, user_id=uuid4(),
        ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
        runtime_settings=AgentRuntimeSettings(),
    )
    assert [call.kwargs["payload"].get("prefixSkipReason") for call in report.call_args_list] == [None] + ["context-overflow"] * 5
    assert [len(call.kwargs["messages"][-1]["content"].split("Conversation:\n")[-1])
            for call in complete.await_args_list[1:]] == [100_000, 85_000, 70_000, 50_000, 35_000]


async def test_compaction_allows_transient_provider_retry(monkeypatch, compaction_db) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="compact")
    transport = AsyncMock(side_effect=[
        ProviderError("Transient failure", status_code=503, retry_after=0),
        ProviderResult(content=_VALID_SUMMARY),
    ])
    monkeypatch.setattr(service_module, "chat_completions", transport)

    result = await AgentRuntime._summarize(
        "USER: Test", 512,
        ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
        runtime_settings=AgentRuntimeSettings(),
    )

    assert transport.await_count == 2
    assert result.content == _VALID_SUMMARY


async def test_compaction_disposes_cancelled_credential_session_without_touching_parent(
    monkeypatch, compaction_db,
) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"}, credential_id=uuid4(),
    )
    model = ModelConfig(provider_id=provider.id, model_id="compact")
    events = []
    started = asyncio.Event()

    async def credential_read(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            compaction_db.is_active = False
            events.append("invalidated")
            raise

    async def close():
        assert compaction_db.is_active is False
        await asyncio.sleep(0)
        events.append("closed")

    compaction_db.get.side_effect = credential_read
    compaction_db.close.side_effect = close
    transport = AsyncMock()
    monkeypatch.setattr(service_module, "chat_completions", transport)
    factory = Mock(side_effect=[AsyncSession(), compaction_db])
    _mock_value = factory
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)

    async with mock_agent_runtime.AsyncSessionFactory() as parent_db:
        record = ChatSession(id=uuid4(), title="Pending parent context")
        parent_db.add(record)
        monkeypatch.setattr(parent_db, "rollback", AsyncMock(wraps=parent_db.rollback))
        monkeypatch.setattr(parent_db, "commit", AsyncMock(wraps=parent_db.commit))
        monkeypatch.setattr(parent_db, "flush", AsyncMock(wraps=parent_db.flush))

        task = asyncio.create_task(AgentRuntime._summarize(
            "USER: Test", 512,
            ai_settings=AiSettings(providers=[provider], models=[model]),
            active_model=model, runtime_settings=AgentRuntimeSettings(),
        ))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["invalidated", "closed"]
        assert factory.call_count == 2
        compaction_db.get.assert_awaited_once()
        compaction_db.close.assert_awaited_once()
        transport.assert_not_awaited()
        parent_db.rollback.assert_not_awaited()
        parent_db.commit.assert_not_awaited()
        parent_db.flush.assert_not_awaited()
        assert parent_db.is_active and parent_db.in_transaction()
        assert record in parent_db.new
        assert record.title == "Pending parent context"


async def test_compaction_propagates_external_cancellation(monkeypatch, compaction_db) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    active = ModelConfig(provider_id=provider.id, model_id="agent")
    compaction = ModelConfig(provider_id=provider.id, model_id="compact")
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def complete(_db, **_kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    complete_mock = AsyncMock(side_effect=complete)
    monkeypatch.setattr(ProviderService, "complete", complete_mock)
    on_update = AsyncMock()
    task = asyncio.create_task(AgentRuntime._summarize(
        "USER: Test", 512,
        ai_settings=AiSettings(
            providers=[provider], models=[active, compaction], compaction_model_id=compaction.id,
        ),
        active_model=active, runtime_settings=AgentRuntimeSettings(), on_update=on_update,
    ))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert cancelled.is_set()
    compaction_db.close.assert_awaited_once()
    complete_mock.assert_awaited_once()
    assert complete_mock.await_args.args == (compaction_db,)
    on_update.assert_awaited_once_with("", False)


@pytest.mark.parametrize(("context_window", "safety", "forked"), [(131_072, 4_096, False), (4_096, 0, True)])
async def test_title_generation_falls_back_to_session_model(monkeypatch, context_window, safety, forked) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "http://local.test/v1"},
    )
    agent = ModelConfig(provider_id=provider.id, model_id="agent")
    session_model = ModelConfig(
        provider_id=provider.id, model_id="session", context_window_tokens=context_window,
    )
    settings = AiSettings(
        providers=[provider],
        models=[agent, session_model],
        default_model_id=agent.id,
    )
    session = ChatSession(
        id=uuid4(),
        title=("Kopie: " if forked else "") + "Default Models in Settings einbauen",
        model_config_id=session_model.id,
        title_generation_status=TitleGenerationStatus.RUNNING.value,
    )
    db = AsyncMock(spec=AsyncSession)
    message = Message(id=uuid4(), session_id=session.id, role="user", content="Mach weiter" if forked else session.title)
    if not forked:
        message.attachments = [MessageAttachment(kind="audio", filename="voice.wav", metadata_json={"voiceMessage": True})]
    db.get.side_effect = [session, message]

    async def load(_db, settings_type):
        return settings if settings_type is AiProviderSettings else AgentRuntimeSettings(safety_reserve_tokens=safety)

    monkeypatch.setattr(SettingsStore, "load", load)
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    transport = AsyncMock(return_value=ProviderResult(content="Standardmodelle konfigurieren"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=uuid4()))
    monkeypatch.setattr(service_module, "finish_attempt", AsyncMock())
    complete = AsyncMock(wraps=ProviderService.complete)
    monkeypatch.setattr(ProviderService, "complete", complete)
    publish = AsyncMock()
    monkeypatch.setattr(run_events, "publish", publish)
    db.scalar.return_value = session.id
    run_id = uuid4()

    await AgentRuntime._generate_title(
        run_id,
        session.id,
        message.id,
        session.title if forked else "Sprachnachricht",
    )

    assert complete.await_args.kwargs["model"].id == session_model.id
    assert complete.await_args.kwargs["messages"][1]["content"] == (
        "Previous conversation title: Default Models in Settings einbauen\n\nMach weiter"
        if forked else "Default Models in Settings einbauen"
    )
    assert complete.await_args.kwargs["max_output_tokens"] == 2_048
    assert complete.await_args.kwargs["safety_reserve_tokens"] == safety
    assert transport.await_args.kwargs["request"].max_output_tokens == 2_048
    statement = db.scalar.await_args.args[0]
    assert "chat_sessions.title" in str(statement)
    assert "Standardmodelle konfigurieren" in statement.compile().params.values()
    assert TitleGenerationStatus.COMPLETED.value in statement.compile().params.values()
    db.commit.assert_awaited_once()
    publish.assert_awaited_once_with(
        run_id,
        {
            "type": "session.title.updated",
            "sessionId": str(session.id),
            "title": "Standardmodelle konfigurieren",
        },
    )


async def test_title_generation_waits_for_agent_run(monkeypatch) -> None:
    release_run = asyncio.Event()
    factory_calls = 0
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = None

    async def run_worker() -> None:
        await release_run.wait()

    def session_factory():
        nonlocal factory_calls
        factory_calls += 1
        return nullcontext(db)

    _mock_value = session_factory
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    run_task = asyncio.create_task(run_worker())
    title_task = asyncio.create_task(
        AgentRuntime._generate_title(
            uuid4(), uuid4(), uuid4(), "Erste Nachricht", after=run_task
        )
    )
    await asyncio.sleep(0)

    assert factory_calls == 0

    release_run.set()
    await title_task
    assert factory_calls == 1


async def test_title_generation_skips_cancelled_agent_run(monkeypatch) -> None:
    db = AsyncMock(spec=AsyncSession)
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    complete = AsyncMock()
    monkeypatch.setattr(ProviderService, "complete", complete)
    run_task = asyncio.create_task(asyncio.sleep(10))
    run_task.cancel()
    await asyncio.gather(run_task, return_exceptions=True)

    await AgentRuntime._generate_title(
        uuid4(), uuid4(), uuid4(), "Erste Nachricht", after=run_task
    )

    complete.assert_not_awaited()
    db.commit.assert_not_awaited()


async def test_title_generation_does_not_overwrite_manual_title(monkeypatch) -> None:
    session = ChatSession(
        title="Manuell gesetzt",
        title_generation_status=TitleGenerationStatus.RUNNING.value,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = session
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    complete = AsyncMock()
    monkeypatch.setattr(ProviderService, "complete", complete)

    await AgentRuntime._generate_title(
        uuid4(),
        session.id,
        uuid4(),
        "Erste Nachricht",
    )

    complete.assert_not_awaited()
    db.execute.assert_not_awaited()
    assert session.title_generation_status == TitleGenerationStatus.SKIPPED.value
    db.commit.assert_awaited_once()


def test_generated_title_is_normalized_and_bounded() -> None:
    assert initial_session_title("Automatische Titel für lange Sprachnachrichten") == "Automatische Titel für lange"
    assert _generated_session_title('  "Kurzer   Titel"  ') == "Kurzer Titel"
    assert _generated_session_title("x" * 100) == "x" * 50
    assert _generated_session_title("<think>Nur Reasoning</think>") is None


def test_title_repair_budget_uses_provider_signals_and_model_limit() -> None:
    reasoning_only = ProviderResult(
        reasoning=PublicReasoning("Analyse"),
        usage={"output_tokens": 512, "reasoning_tokens": 512},
        finish_reason="length",
    )

    assert repair_title_output_budget(1_024, 16_384, reasoning_only) == 4_096
    assert repair_title_output_budget(1_024, 2_048, reasoning_only) == 2_048
    assert repair_title_output_budget(256, 300, ProviderResult()) == 300
    assert initial_title_output_budget(None) == 2_048
    assert initial_title_output_budget(64) == 64
    assert repair_title_output_budget(2_048, None, reasoning_only) == 4_096
    assert repair_title_output_budget(64, 64, reasoning_only) == 64


@pytest.mark.parametrize(
    ("manual", "discovered", "expected"),
    [(None, None, [2_048, 4_096]), (128, None, [128, 128]), (None, 64, [64, 64]), (128, 64, [64, 64])],
)
async def test_title_generation_repairs_empty_visible_output(
    monkeypatch, manual, discovered, expected,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id, model_id="title",
        max_output_tokens=manual, discovered_max_output_tokens=discovered,
    )
    settings = AiSettings(
        providers=[provider], models=[model], title_generation_model_id=model.id
    )
    session = ChatSession(
        id=uuid4(),
        title="Ausgangstitel",
        title_generation_status=TitleGenerationStatus.RUNNING.value,
    )
    db = AsyncMock(spec=AsyncSession)
    message = Message(id=uuid4(), session_id=session.id, role="user", content=session.title)
    db.get.side_effect = [session, message]
    db.scalar.return_value = session.id

    async def load(_db, settings_type):
        return settings if settings_type is AiProviderSettings else AgentRuntimeSettings(safety_reserve_tokens=128)

    complete = AsyncMock(
        side_effect=[
            ProviderResult(
                reasoning=PublicReasoning("Nur Reasoning"),
                usage={"output_tokens": 1_024, "reasoning_tokens": 1_024},
                finish_reason="length",
            ),
            ProviderResult(content="Reparierter Titel", finish_reason="stop"),
        ]
    )
    monkeypatch.setattr(SettingsStore, "load", load)
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(ProviderService, "complete", complete)
    monkeypatch.setattr(run_events, "publish", AsyncMock())

    await AgentRuntime._generate_title(
        uuid4(), session.id, message.id, "Ausgangstitel"
    )

    assert complete.await_count == 2
    assert [call.kwargs["safety_reserve_tokens"] for call in complete.await_args_list] == [128, 128]
    assert [
        call.kwargs["max_output_tokens"] for call in complete.await_args_list
    ] == expected
    repair_prompt = complete.await_args.kwargs["messages"][0]["content"]
    assert "previous attempt" in repair_prompt
    assert "only the final title" in repair_prompt
    statement = db.scalar.await_args.args[0]
    assert "Reparierter Titel" in statement.compile().params.values()


async def test_title_generation_persists_failed_status(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="title")
    settings = AiSettings(
        providers=[provider], models=[model], title_generation_model_id=model.id
    )
    session = ChatSession(
        id=uuid4(),
        title="Fehlerfall",
        title_generation_status=TitleGenerationStatus.RUNNING.value,
    )
    db = AsyncMock(spec=AsyncSession)
    message = Message(id=uuid4(), session_id=session.id, role="user", content=session.title)
    db.get.side_effect = [session, message]

    async def load(_db, settings_type):
        return settings if settings_type is AiProviderSettings else AgentRuntimeSettings()

    monkeypatch.setattr(SettingsStore, "load", load)
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    monkeypatch.setattr(
        ProviderService, "complete", AsyncMock(side_effect=RuntimeError("kaputt"))
    )

    await AgentRuntime._generate_title(
        uuid4(), session.id, message.id, "Fehlerfall"
    )

    db.rollback.assert_awaited_once()
    statement = db.execute.await_args.args[0]
    assert TitleGenerationStatus.FAILED.value in statement.compile().params.values()
    db.commit.assert_awaited_once()


def test_title_input_uses_extracted_text_and_bounds_filename_fallback() -> None:
    assert "Quarterly revenue" in title_input(
        "", [("report.pdf", "Quarterly revenue increased")]
    )
    fallback = title_input("", [("a" * 3_000, None), ("photo.png", None)])
    assert fallback.startswith("Attachments: ")
    assert len(fallback) <= 4_000
    assert fallback.endswith("photo.png")
    mixed = title_input(
        "", [("report.pdf", "Quarterly revenue increased"), ("recording.wav", None)]
    )
    assert "Quarterly revenue" in mixed
    assert "recording.wav" in mixed
    long_mixed = title_input(
        "", [("report.pdf", "x" * 5_000), ("recording.wav", None)]
    )
    assert len(long_mixed) <= 4_000
    assert long_mixed.endswith("recording.wav")
    many_filenames = title_input(
        "User question",
        [(f"{index}-{'x' * 990}.txt", None) for index in range(8)],
    )
    assert many_filenames.startswith("User question")
    assert "7-" in many_filenames


@pytest.mark.parametrize(
    ("title_supports_images", "fallback_enabled", "expected_model_id"),
    [
        (True, True, "title"),
        (False, True, "vision"),
        (False, False, "title"),
    ],
)
async def test_title_generation_routes_current_images_in_one_request(
    monkeypatch,
    title_supports_images: bool,
    fallback_enabled: bool,
    expected_model_id: str,
) -> None:
    provider = LlmProviderConfig(name="Public", adapter_type="openai-compatible")
    title_model = ModelConfig(
        provider_id=provider.id,
        model_id="title",
        supports_image_input=title_supports_images,
    )
    vision_model = ModelConfig(
        provider_id=provider.id,
        model_id="vision",
        supports_image_input=True,
    )
    settings = AiSettings(
        providers=[provider],
        models=[title_model, vision_model],
        title_generation_model_id=title_model.id,
        vision_model_id=vision_model.id,
        title_vision_fallback_enabled=fallback_enabled,
    )
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        title="report.pdf, photo.png",
        title_generation_status=TitleGenerationStatus.RUNNING.value,
    )
    message = Message(
        id=uuid4(),
        session_id=session.id,
        role="user",
        content="",
        trust_level="private",
    )
    document = MessageAttachment(
        id=uuid4(),
        message_id=message.id,
        position=0,
        kind="document",
        mime_type="application/pdf",
        size_bytes=100,
        sha256="a" * 64,
        file_path=f"attachments/{uuid4()}/report.pdf",
        filename="report.pdf",
        processing_status="ready",
    )
    image = MessageAttachment(
        id=uuid4(),
        message_id=message.id,
        position=1,
        kind="image",
        mime_type="image/png",
        size_bytes=100,
        sha256="b" * 64,
        file_path=f"attachments/{uuid4()}/photo.png",
        filename="photo.png",
        processing_status="ready",
    )
    message.attachments = [document, image]
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [session, message]
    db.scalar.return_value = session.id

    async def load(_db, settings_type):
        return settings if settings_type is AiProviderSettings else AgentRuntimeSettings()

    attachment_service = SimpleNamespace(
        read_derived_text=lambda _attachment, _session_id: "Quarterly revenue increased",
        read_image=AsyncMock(return_value=b"verified image"),
    )
    complete = AsyncMock(return_value=ProviderResult(content="Quarterly report"))
    monkeypatch.setattr(SettingsStore, "load", load)
    def _mock_value():
        return nullcontext(db)
    for _mock_target in (mock_agent_runtime, mock_agent_summarization, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AsyncSessionFactory', _mock_value)
    def _mock_value():
        return attachment_service
    for _mock_target in (mock_agent_runtime, mock_agent_loop, mock_agent_titles,):
        monkeypatch.setattr(_mock_target, 'AttachmentService', _mock_value)
    monkeypatch.setattr(ProviderService, "complete", complete)
    monkeypatch.setattr(run_events, "publish", AsyncMock())

    await AgentRuntime._generate_title(
        uuid4(), session.id, message.id, session.title
    )

    assert complete.await_count == 1
    assert complete.await_args.kwargs["model"].model_id == expected_model_id
    assert "Quarterly revenue increased" in complete.await_args.kwargs["messages"][1][
        "content"
    ]
    image_inputs = complete.await_args.kwargs["media_inputs"]
    if title_supports_images or fallback_enabled:
        assert len(image_inputs) == 1
        assert image_inputs[0].data == b"verified image"
        attachment_service.read_image.assert_awaited_once_with(image, session.id, current_only=True)
    else:
        assert image_inputs == []
        attachment_service.read_image.assert_not_awaited()

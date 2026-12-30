import asyncio
import base64
import json
import re
import wave
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from document_helpers import document_bytes, pdf_bytes
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import __version__
from mato_loop_backend.agent import context as context_module
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.projection import ContextProjection, message_dict
from mato_loop_backend.agent.run_contracts import _VisibleResponse
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.agent.turn_context import TurnCounts
from mato_loop_backend.events import run_events
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.media.attachments import AttachmentService, validate_image
from mato_loop_backend.media.processing import document_mime_type
from mato_loop_backend.models import AgentRun, ChatSession, Message
from mato_loop_backend.providers import (
    anthropic,
    lemonade,
    openai_compatible,
    output_budget,
    token_counting,
)
from mato_loop_backend.providers import service as service_module
from mato_loop_backend.providers.base import (
    HOST_RUNTIME_CONTEXT,
    ProviderError,
    ProviderMedia,
    ProviderMediaInput,
    ProviderRequest,
    ProviderResult,
    ProviderTurnState,
    PublicReasoning,
    ToolCall,
    select_provider_media,
)
from mato_loop_backend.providers.github_copilot import account as github_copilot
from mato_loop_backend.providers.openai_compatible import (
    _chat_body,
    _responses_body,
    discover_models,
)
from mato_loop_backend.providers.output_budget import (
    allocate_output_tokens,
    estimate_request_input_tokens,
    generation_reserve,
    guarded_input_tokens,
    output_token_limit,
    raw_input_budget,
)
from mato_loop_backend.providers.service import ProviderService, _with_retries
from mato_loop_backend.providers.settings_service import ProviderSettingsService
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.settings.models import (
    AgentRuntimeSettings,
    AiSettings,
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelInputModality,
    ReasoningEffort,
    TrustLevel,
)

pytestmark = pytest.mark.usefixtures("mock_db_settings")


@pytest.mark.parametrize("outcome", ["supported", "unsupported", "timeout", "invalid"])
async def test_server_token_count_uses_protected_request_and_caches_failures(monkeypatch, caplog, outcome):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="model-alias")
    prepared = await ProviderService.prepare_request(
        provider=provider, model=model, messages=[{"role": "user", "content": "anna@example.com"}],
        tools=[{"name": "read", "parameters": {"type": "object"}}],
        pseudonymization_enabled=True, pseudonymization_key=b"r" * 32,
    )
    requests = []

    def respond(request):
        requests.append(request)
        if outcome == "timeout":
            raise httpx.ReadTimeout("sensitive details")
        return httpx.Response(404 if outcome == "unsupported" else 200, json={"count": True if outcome == "invalid" else 123})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(token_counting.httpx, "AsyncClient", lambda **kwargs: client)
    with caplog.at_level("INFO", logger=token_counting.__name__):
        first = await ProviderService.count_input_tokens(AsyncMock(spec=AsyncSession), provider=provider, prepared=prepared)
    if outcome == "supported":
        assert (first, str(requests[0].url), json.loads(requests[0].content)) == (
            123, "http://local.test/tokenize",
            {key: _chat_body(prepared.request)[key] for key in ("model", "messages", "tools")},
        )
    else:
        second = await ProviderService.count_input_tokens(AsyncMock(spec=AsyncSession), provider=provider, prepared=prepared)
        assert (first, second, len(requests)) == (None, None, 1)
        assert [record.getMessage() for record in caplog.records if record.name == token_counting.__name__] == [
            "Provider token count unavailable: " + {
                "timeout": "ReadTimeout", "unsupported": "status=404", "invalid": "invalid count (status=200)",
            }[outcome]
        ]


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
async def test_usage_calibration_scales_growth_without_a_serialized_prefix(api_type):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", config={"api_type": api_type})
    model = ModelConfig(provider_id=provider.id, model_id="model")
    user = {"role": "user", "content": "Original", "source_message_id": "user-1"}

    async def prepare(messages, *, destination="original"):
        return await ProviderService.prepare_request(
            provider=provider, model=model, tools=[], messages=messages, replay_binding={"endpoint": destination},
        )

    original = await prepare([user])
    sample = token_counting.ChatUsageSample.record(original.usage_history, 100, 250)
    assert sample is not None
    sample = token_counting.ChatUsageSample.restore(sample.snapshot())
    assert sample is not None
    extended = [{**user, "content": "Changed host framing\nOriginal"},
                {"role": "assistant", "content": "Reply", "source_message_id": "assistant-1"}]
    assert sample.calibrated_tokens((await prepare(extended)).usage_history, 110) == 270
    for changed in (
        await prepare(extended, destination="other"),
        await prepare([{**user, "source_message_id": "user-2"}]),
        await prepare([{"role": "system", "content": "Summary", "_host_checkpoint": "end"}, *extended]),
    ):
        assert sample.calibrated_tokens(changed.usage_history, 110) is None


async def test_preparation_reuses_only_unchanged_schema_and_message_work(monkeypatch):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="test", discovery_metadata={"owned_by": "llamacpp"})
    parameters = {"type": "object", "properties": {"x": {"type": "string", "maxLength": 10}}}
    tools = [{"name": "inspect", "parameters": parameters}]
    text = 'λ"\\\n' * 1024
    computer = {"executionAgentId": "one", "executionAgentAlias": "local"}
    messages = [
        {"role": "user", "content": text},
        {"role": "assistant", "tool_calls": [{"id": "0", "name": "inspect", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "0", "content": '{"value":42,"hostSelectedComputer":"spoof"}',
         "recorded_computer": computer},
    ]
    project = Mock(wraps=service_module._project_provider_tools)
    encode = Mock(wraps=json.dumps)
    decode = Mock(wraps=json.loads)
    monkeypatch.setattr(context_module, "json", SimpleNamespace(loads=decode, dumps=json.dumps))
    monkeypatch.setattr(service_module, "_project_provider_tools", project)
    monkeypatch.setattr(output_budget, "json", SimpleNamespace(dumps=encode))

    async def prepare(counts, previous=None):
        candidate = await ProviderService.prepare_request(
            provider=provider, model=model, tools=tools, messages=messages, chat=True,
            preparation_cache=counts.preparation_cache, prepared_request=previous,
        )
        body = (_responses_body if candidate.api_type == "responses" else _chat_body)(candidate.request)
        assert candidate.estimated_input_tokens == estimate_request_input_tokens(body, model.characters_per_token)
        return candidate

    counts = TurnCounts()
    first = await prepare(counts)
    messages.append({"role": "system", "content": "Guidance"})
    await prepare(counts, first)
    messages.extend([
        {"role": "assistant", "tool_calls": [{"id": "1", "name": "inspect", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "1", "content": "result"},
    ])
    counts = counts.next_request()
    current = await prepare(counts)
    assert project.call_count == sum(call.args[0] == text for call in encode.call_args_list) == 1
    assert sum(call.args[0] == messages[2]["content"] for call in decode.call_args_list) == 1

    # Equal dictionaries can produce different wire bytes, even on a full-candidate lookup.
    computer["executionAgentId"] = computer.pop("executionAgentId")
    current = await prepare(counts, current)
    assert current.request.messages[2]["content"] == json.dumps(
        {"value": 42, "hostSelectedComputer": computer}, separators=(",", ":"),
    )
    parameters["type"] = parameters.pop("type")
    reordered = await prepare(counts, current)
    assert list(reordered.request.tools[0]["parameters"]) == ["properties", "type"]
    model.discovery_metadata.clear()
    unstripped = await prepare(counts, reordered)
    assert unstripped.request.tools == tools
    provider.config["api_type"] = "responses"
    switched = await prepare(counts, unstripped)
    messages[0]["content"] = "x" * len(text)
    changed = await prepare(counts, switched)
    cold = await ProviderService.prepare_request(provider=provider, model=model, tools=tools, messages=messages, chat=True)
    assert json.dumps(_responses_body(changed.request)) == json.dumps(_responses_body(cold.request))

    # Protected requests may reuse verified formatting, not the rewritten text.
    messages[2]["content"] = '{"value":42}'
    options = dict(modalities=frozenset(), preparation_cache=counts.preparation_cache, protected=True)
    for _ in range(2):
        projected, _media = await service_module._provider_projection(messages, **options)
        assert projected[2]["content"] == current.request.messages[2]["content"]
    assert sum(call.args[0] == messages[2]["content"] for call in decode.call_args_list) == 1


async def test_low_projection_estimate_cannot_bypass_final_budget():
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="test", context_window_tokens=2_048, max_output_tokens=100)
    with pytest.raises(ProviderError) as error:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), provider=provider, model=model, tools=[],
            messages=[{"role": "user", "content": "x" * 10_000}], estimated_input_tokens=100,
            safety_reserve_tokens=0,
        )
    assert error.value.code == "agent.contextWindowExceeded"


async def _chat_dispatch(db, prepared, usage):
    projection = ContextProjection(
        prepared.source_messages, prepared.input_tokens, 0, reserved_output_tokens=prepared.reserved_output_tokens,
    )
    sealed = await ContextManager.seal_chat(db, projection, prepared, usage, records=[])
    return dict(prepared_request=sealed, usage_context=usage, before_transport=sealed.commit_context)


@pytest.mark.parametrize("change, error", [
    ("message", "unexpected keyword argument 'messages'"), ("unsealed", "sealed by ContextManager"),
    ("owner", "Invalid chat dispatch"), ("missing", "required keyword-only argument: 'before_transport'"),
    ("noop", "did not commit context"), ("reuse", "Invalid chat dispatch"),
])
async def test_chat_dispatch_rejects_changed_prepared_input(monkeypatch, change, error):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", config={"base_url": "https://local.invalid"})
    model = ModelConfig(provider_id=provider.id, model_id="test")
    options = dict(provider=provider, model=model, tools=[])
    prepared = await ProviderService.prepare_request(
        messages=[{"role": "user", "content": "Original"}], chat=True, **options,
    )
    db = AsyncMock(spec=AsyncSession)
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    dispatch = await _chat_dispatch(db, prepared, UsageContext(uuid4(), "chat", session_id=uuid4()))
    if change == "message":
        dispatch["messages"] = [{"role": "user", "content": "Changed"}]
    elif change == "unsealed":
        dispatch["prepared_request"] = prepared
    elif change == "owner":
        dispatch["usage_context"] = UsageContext(uuid4(), "chat")
    elif change == "missing":
        dispatch.pop("before_transport")
    elif change == "noop":
        dispatch["before_transport"] = AsyncMock()
    elif change == "reuse":
        await ProviderService.complete_chat(db, **dispatch)
        db.commit.assert_awaited_once()
        assert transport.await_args.kwargs["request"].observe_body is None
        transport.reset_mock()
    with pytest.raises(TypeError if change in {"message", "missing"} else RuntimeError, match=error):
        await ProviderService.complete_chat(db, **dispatch)
    transport.assert_not_awaited()


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (2, 2), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


async def test_prepared_request_revalidates_an_in_place_trust_change():
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible", trust_level=TrustLevel.PRIVATE,
                                 pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="test")
    options = dict(provider=provider, model=model, messages=[{"role": "user", "content": "Hello"}], tools=[])
    prepared = await ProviderService.prepare_request(**options)
    provider.trust_level = TrustLevel.PUBLIC
    public = await ProviderService.prepare_request(**options, prepared_request=prepared)
    assert public.request.continuation_scope["trustLevel"] == "public"


def _attachment_reference(
    session_id,
    path: str | None,
    data: bytes,
    *,
    attachment_id=None,
    filename: str = "image.png",
    category: str = "user_upload",
    trust_level: TrustLevel = TrustLevel.PUBLIC,
    file_root_id=None,
    file_id=None,
    file_revision: int | None = None,
    file_path: str | None = None,
) -> dict:
    validated = validate_image(data, "image/png")
    attachment_id = attachment_id or uuid4()
    if path is not None and file_root_id is None:
        file_root_id = session_id
        file_id = attachment_id
        file_revision = 1
        file_path = path
    return {
        "id": str(attachment_id),
        "filename": filename,
        "kind": "image",
        "category": category,
        "mime_type": validated.mime_type,
        "size_bytes": validated.size_bytes,
        "sha256": validated.sha256,
        "trust_level": trust_level.value,
        "session_id": str(session_id),
        "file_root_id": str(file_root_id) if file_root_id else None,
        "file_id": str(file_id) if file_id else None,
        "file_revision": file_revision,
        "file_path": file_path,
    }


@pytest.mark.parametrize("replay", [{"chat_reasoning_details": [{"data": "opaque"}]}, {"chat_reasoning_content": "Explicit reasoning"}])
async def test_complete_passes_model_capabilities_and_explicit_timeout(monkeypatch, replay) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        pseudonymization_enabled=False,
        config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="local-model",
        config={
            "max_output_tokens": 768,
            "supports_parallel_tool_calls": True,
            "supports_streaming": False,
            "temperature": 0.4,
        },
    )
    captured = {}

    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(
            content="OK",
            provider_data=dict(replay),
        )

    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[{"name": "read_file", "parameters": {}}],
        tool_choice="required",
        timeout=12,
        prompt_cache_key="ignored-for-chat-completions",
    )

    request = captured["request"]
    assert result.content == "OK"
    assert request.max_output_tokens == 768
    assert request.supports_parallel_tool_calls is True
    assert request.stream is False
    assert request.temperature == 0.4
    assert request.timeout == 12
    assert request.tool_choice == "required"
    assert request.prompt_cache_key is None
    assert result.provider_data["continuation_scope"]["providerId"] == str(provider.id)


@pytest.mark.parametrize(
    ("adapter_type", "metadata", "projected", "include_usage"),
    [
        ("openai-compatible", {"owned_by": "llamacpp"}, True, True),
        ("lemonade", {"recipe": "llamacpp"}, True, True),
        ("openai-compatible", {"owned_by": "vendor"}, False, True),
        ("lemonade", {"recipe": "flm"}, False, True),
    ],
)
async def test_complete_relaxes_only_llamacpp_repetition_limits(
    monkeypatch, adapter_type, metadata, projected, include_usage
) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type=adapter_type,
        pseudonymization_enabled=False,
        config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="local-model",
        discovery_metadata=metadata,
    )
    tools = [
        {
            "name": "complex_tool",
            "parameters": {
                "$defs": {
                    "Item": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 2_000,
                    }
                },
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {"$ref": "#/$defs/Item"},
            },
        }
    ]
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)

    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=tools,
    )

    request = transport.await_args.kwargs["request"]
    sent = request.tools
    assert (sent != tools) is projected
    assert ("maxItems" not in sent[0]["parameters"]) is projected
    assert ("maxLength" not in sent[0]["parameters"]["$defs"]["Item"]) is projected
    assert sent[0]["parameters"]["minItems"] == 1
    assert sent[0]["parameters"]["items"] == {"$ref": "#/$defs/Item"}
    assert tools[0]["parameters"]["maxItems"] == 50
    assert tools[0]["parameters"]["$defs"]["Item"]["maxLength"] == 2_000
    assert request.include_usage is include_usage
    assert result.provider_data["output_budget"]["finalEstimatedInputTokens"] == (
        estimate_request_input_tokens(_chat_body(request), model.characters_per_token)
    )


async def test_complete_validates_and_transports_direct_audio_and_video(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="vLLM",
        adapter_type="openai-compatible",
        pseudonymization_enabled=False,
        config={"base_url": "http://vllm.test/v1", "api_type": "chat_completions"},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="multimodal",
        input_modalities={
            ModelInputModality.TEXT,
            ModelInputModality.AUDIO,
            ModelInputModality.VIDEO,
        },
    )
    captured = {}

    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(content="OK")

    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)
    inputs = [
        ProviderMediaInput(0, b"RIFFaudio", "audio/wav", "audio"),
        ProviderMediaInput(0, b"video", "video/mp4", "video"),
    ]

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
        media_inputs=inputs,
    )

    media = captured["request"].media
    assert base64.b64decode(media[0].data_base64) == b"RIFFaudio"
    assert base64.b64decode(media[1].data_url.split(",", 1)[1]) == b"video"
    assert "RIFFaudio" not in repr(inputs)
    assert "UklGRmF1ZGlv" not in repr(media)


@pytest.mark.parametrize(
    ("adapter_type", "api_type", "modality", "mime_type"),
    [
        ("openai-compatible", "responses", "audio", "audio/wav"),
        ("openai-compatible", "chat_completions", "office", document_mime_type("docx")),
        ("openai-codex", "responses", "video", "video/mp4"),
        ("lemonade", "chat_completions", "audio", "audio/wav"),
    ],
)
async def test_complete_rejects_native_media_on_unsupported_transport(
    adapter_type: str, api_type: str, modality: str, mime_type: str,
) -> None:
    provider = LlmProviderConfig(
        name="Unsupported",
        adapter_type=adapter_type,
        config={"base_url": "http://provider.test/v1", "api_type": api_type},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="multimodal",
        input_modalities={"text", modality},
    )

    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=model,
            messages=[{"role": "user", "content": "Test"}],
            tools=[],
            media_inputs=[ProviderMediaInput(0, b"media", mime_type, modality)],
        )

    assert exc_info.value.public_code == "provider.modelCapabilityUnavailable"


async def test_complete_rejects_unconfigured_or_oversized_native_media(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(
        name="Public",
        adapter_type="openai-compatible",
        config={"base_url": "http://provider.test/v1"},
    )
    text_model = ModelConfig(provider_id=provider.id, model_id="text")
    audio_model = ModelConfig(
        provider_id=provider.id,
        model_id="audio",
        input_modalities={"text", "audio"},
    )
    media = ProviderMediaInput(0, b"audio", "audio/wav", "audio")

    with pytest.raises(ProviderError) as unsupported:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=text_model,
            messages=[{"role": "user", "content": "Test"}],
            tools=[],
            media_inputs=[media],
        )
    assert unsupported.value.public_code == "provider.modelCapabilityUnavailable"
    monkeypatch.setattr(service_module, "MAX_PROVIDER_AUDIO_BYTES", 4)
    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=audio_model,
            messages=[{"role": "user", "content": "Test"}],
            tools=[],
            media_inputs=[media],
        )

    assert exc_info.value.public_code == "provider.responseTooLarge"


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
async def test_public_complete_pseudonymizes_and_restores_request_scope(
    monkeypatch, api_type,
) -> None:
    provider = LlmProviderConfig(
        name="Public",
        adapter_type="openai-compatible",
        config={"base_url": "http://public.test/v1", "api_type": api_type},
    )
    model = ModelConfig(provider_id=provider.id, model_id="public-model")
    streamed: list[str] = []
    reasoned: list[tuple[str, str]] = []

    async def fake_chat_completions(**kwargs):
        request = kwargs["request"]
        serializer = _responses_body if api_type == "responses" else _chat_body
        assert estimate_request_input_tokens(serializer(request)) == prepared.estimated_input_tokens
        assert request.messages == prepared.request.messages
        protected = request.messages[-1]["content"]
        assert "anna@example.com" not in protected
        assert "provider_data" not in request.messages[-1]
        assert request.messages[0]["role"] == "system"
        assert "Host privacy placeholders" in request.messages[0]["content"]
        markers = re.findall(r"\[\[MLP_[A-F0-9]{32}\]\]", protected)
        assert markers
        pseudonym = markers[-1]
        await kwargs["on_delta"]("Kontakt: " + pseudonym[:7])
        await kwargs["on_delta"](pseudonym[7:])
        await kwargs["on_reasoning"]("Pruefe " + pseudonym, "summary")
        return ProviderResult(
            content="Antwort an " + pseudonym,
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name="send_mail",
                    arguments={"address": pseudonym, "nested": [pseudonym]},
                ),
            ],
            provider_data={
                "responses_output_items": [{"type": "reasoning", "encrypted_content": "opaque"},
                                           {"type": "message", "content": [{"text": "not canonical"}]}],
                "chat_reasoning_details": [{"data": "opaque"}],
                "chat_reasoning_content": "Private reasoning for " + pseudonym,
            },
            reasoning=PublicReasoning(text="Gedanke zu " + pseudonym),
        )

    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)
    monkeypatch.setattr(service_module, "responses_api", fake_chat_completions)
    messages = [{
        "role": "user",
        "content": "Schreibe an anna@example.com",
        "provider_data": {"responses_output_items": [{"id": "previous"}]},
    }]
    original = deepcopy(messages)
    db = AsyncMock(spec=AsyncSession)
    binding = ProviderService.context_destination(provider, TrustLevel.PUBLIC, True)
    options = dict(provider=provider, model=model, tools=[], target_trust_level=TrustLevel.PUBLIC,
                   pseudonymization_key=b"r" * 32, replay_binding=binding)
    prepared = await ProviderService.prepare_request(
        messages=messages, **options,
    )
    unprotected = await ProviderService.prepare_request(
        provider=provider, model=model, messages=messages, tools=[],
        pseudonymization_enabled=False,
    )
    assert prepared.estimated_input_tokens > unprotected.estimated_input_tokens

    result = await ProviderService.complete(
        db,
        messages=messages,
        **options,
        on_delta=lambda text: _append_async(streamed, text),
        on_reasoning=lambda text, kind: _append_async(reasoned, (text, kind)),
    )

    assert "".join(streamed) == "Kontakt: anna@example.com"
    assert "".join(text for text, _kind in reasoned) == "Pruefe anna@example.com"
    assert result.content == "Antwort an anna@example.com"
    assert result.tool_calls[0].arguments == {
        "address": "anna@example.com",
        "nested": ["anna@example.com"],
    }
    assert result.reasoning is not None
    assert result.reasoning.text == "Gedanke zu anna@example.com"
    data = {**result.provider_data, "usage": {"reasoning_tokens": 32, "output_tokens": 100}}
    history = [*messages, {"role": "assistant", "content": result.content, "provider_data": data}]
    for key in (b"r", b"s"):
        replay = await ProviderService.prepare_request(messages=history, **(options | {"pseudonymization_key": key * 32}))
        if api_type == "responses":
            body = _responses_body(replay.request)
            assert replay.estimated_input_tokens == estimate_request_input_tokens(body) + (32 if key == b"r" else 0)
            items = body["input"]
            assert [i.get("encrypted_content") for i in items if i.get("type") == "reasoning"] == (["opaque"] if key == b"r" else [])
            assert items[-1] == {"role": "assistant", "content": [{"type": "output_text", "text": replay.request.messages[-1]["content"]}]}
            assert "not canonical" not in str(items)
        else:
            reasoning = _chat_body(replay.request)["messages"][-1].get("reasoning_content")
            assert reasoning == ("Private reasoning for " + prepared.request.messages[-1]["content"].split()[-1] if key == b"r" else None)
    assert messages == original
    assert result.provider_data["output_budget"]["finalEstimatedInputTokens"] == prepared.estimated_input_tokens


async def test_responses_retries_once_without_rejected_encrypted_reasoning(monkeypatch):
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible", pseudonymization_enabled=True,
                                 config={"api_type": "responses", "base_url": "https://responses.example.test"})
    model = ModelConfig(provider_id=provider.id, model_id="model")
    options = dict(provider=provider, model=model, tools=[], pseudonymization_key=b"r" * 32,
                   replay_binding={"sessionId": "test"})
    messages = [{"role": "user", "content": "Start"}]
    first = await ProviderService.prepare_request(messages=messages, **options)
    messages += [
        {"role": "assistant", "content": "Answer", "provider_data": {
            "continuation_scope": first.request.continuation_scope,
            "responses_output_items": [{"type": "reasoning", "encrypted_content": "opaque"}],
        }},
        {"role": "user", "content": "Continue"},
    ]
    bodies = []
    timeline = []
    freeze = AsyncMock()

    async def transport(*, request, **kwargs):
        freeze.assert_awaited_once()
        bodies.append(_responses_body(request)["input"])
        if len(bodies) == 1:
            raise openai_compatible._failed_response_error({
                "error": {"code": "invalid_encrypted_content"},
            })
        if len(bodies) == 2:
            raise ProviderError("Rate limited", status_code=429, retry_after=0)
        return ProviderResult(content="OK")

    monkeypatch.setattr(service_module, "responses_api", transport)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), messages=messages, safety_reserve_tokens=512, **options,
        before_transport=freeze,
        on_transport_event=lambda event, data: timeline.append((event, data.copy())),
    )
    first, retry, after_rate_limit = bodies
    assert retry == after_rate_limit == [item for item in first if item.get("encrypted_content") != "opaque"] != first
    assert [
        (data["attempt"], data["retryDecision"], data["retryReason"])
        for event, data in timeline if event == "model.transportFailed"
    ] == [(1, "retry", "withoutEncryptedReasoning"), (2, "retry", "transientError")]
    service_module._rejected_responses_reasoning.clear()
    messages += [{"role": "assistant", "content": result.content, "provider_data": result.provider_data}]
    prepared = await ProviderService.prepare_request(messages=json.loads(json.dumps(messages)), **options)
    assert not any(item.get("encrypted_content") for item in _responses_body(prepared.request)["input"])


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
@pytest.mark.parametrize("trust_level", ["public", "private"])
async def test_run_privacy_keeps_serialized_prefix_and_request_scope(monkeypatch, api_type, trust_level) -> None:
    provider = LlmProviderConfig(
        name="Public", adapter_type="openai-compatible",
        trust_level=trust_level,
        config={"base_url": "http://public.test/v1", "api_type": api_type},
    )
    model = ModelConfig(provider_id=provider.id, model_id="public-model")
    options = dict(provider=provider, model=model, tools=[], pseudonymization_key=b"r" * 32,
                   pseudonymization_cache=service_module.ProtectionCache(), preparation_cache=service_module.PreparationCache())
    source = [{"role": "user", "content": "Contact anna@example.com"}]
    first = await ProviderService.prepare_request(messages=source, **options)
    # Candidate preparation neither changes identities nor grants later restoration access.
    await ProviderService.prepare_request(
        messages=[{"role": "user", "content": "discarded@example.com"}], **options,
    )
    second = await ProviderService.prepare_request(
        messages=[*source, {"role": "assistant", "content": "Noted"},
                  {"role": "user", "content": "Also bob@example.com"}], **options,
    )
    serializer = _responses_body if api_type == "responses" else _chat_body
    field = "input" if api_type == "responses" else "messages"
    before, after = serializer(first.request), serializer(second.request)
    assert after[field][:len(before[field])] == before[field]
    old_marker = first.request.messages[-1]["content"].removeprefix("Contact ")

    async def response(**kwargs):
        assert kwargs["request"].messages == first.request.messages
        return ProviderResult(content=old_marker)

    monkeypatch.setattr(service_module, "chat_completions", response)
    monkeypatch.setattr(service_module, "responses_api", response)
    projection = AsyncMock(wraps=service_module._provider_projection)
    monkeypatch.setattr(service_module, "_provider_projection", projection)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), prepared_request=first,
    )
    assert projection.await_count == 0
    assert result.content == "anna@example.com"

    current = await ProviderService.prepare_request(
        messages=[{"role": "user", "content": old_marker}], **options,
    )
    assert current.pseudonymizer is not None
    with pytest.raises(service_module.PseudonymizationError):
        current.pseudonymizer.restore_value({"recipient": old_marker})

    chat = await ProviderService.prepare_request(chat=True, messages=[
        {"role": "system", "content": "System"}, {"role": "user", "content": old_marker}, *source,
    ], **options)
    summary = chat.for_compaction(2, {})
    with pytest.raises(service_module.PseudonymizationError):
        summary.pseudonymizer.restore_text(old_marker)
    assert chat.pseudonymizer.restore_text(old_marker) == result.content


async def test_retained_prefix_tracks_reference_changes_without_editing_chat():
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="local")
    ref = str(uuid4())
    options = dict(chat=True, provider=provider, model=model, tools=[], messages=[{"role": "user", "content": ref}])
    before = await ProviderService.prepare_request(**options)
    current = await ProviderService.prepare_request(**options, prepared_request=before, live_refs={ref})
    assert current.request.messages == before.request.messages and ref not in str(current.for_compaction(1, set()).request.messages)


@pytest.mark.parametrize("privacy", [False, True])
@pytest.mark.parametrize("api,serialize,transport", [
    ("chat_completions", _chat_body, "chat_completions"), ("responses", _responses_body, "responses_api"),
])
async def test_compaction_reuses_only_delivered_live_fields(monkeypatch, api, serialize, transport, privacy):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", pseudonymization_enabled=privacy,
                                 config={"api_type": api, "base_url": "https://local.test/v1"})
    model = ModelConfig(provider_id=provider.id, model_id="local")
    owner, session, run = uuid4(), uuid4(), uuid4()
    ref = f"run-secret:{uuid4()}"
    messages = [{"role": "user", "content": f"Reference {ref}"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call", "name": "shell_run", "arguments": {"environment": {"ACCESS": ref}}}]},
                {"role": "tool", "tool_call_id": "call", "content": "OK"}]
    options = dict(chat=True, provider=provider, model=model, tools=[], run_id=run, messages=messages, live_refs={ref},
                   pseudonymization_key=b"q" * 32, replay_binding={"provider": str(provider.id)})
    chat = await ProviderService.prepare_request(**options)
    db = AsyncMock(spec=AsyncSession)

    async def send(request, **_):
        await request.observe_body(serialize(request))
        return ProviderResult(content="OK")

    monkeypatch.setattr(service_module, transport, send)
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    usage = UsageContext(owner, "chat", session, run)
    result = await ProviderService.complete_chat(db, **await _chat_dispatch(db, chat, usage))
    receipts = result.reference_receipts
    assert receipts and ref not in str(receipts)
    proof = dict(owner=owner, session=session, receipts=receipts)
    key = "messages" if api == "chat_completions" else "input"
    summary = chat.for_compaction(3, set(), **proof)
    assert serialize(summary.request)[key][:-1] == serialize(chat.request)[key]
    masked = serialize(chat.for_compaction(3, set()).request)[key]
    assert masked != serialize(summary.request)[key]
    for rejected in ({"session": uuid4()}, {"owner": uuid4()}, {"receipts": ()}):
        assert serialize(chat.for_compaction(3, set(), **(proof | rejected)).request)[key] == masked
    assert not chat.delivered_references({key: []}, owner, session)
    for changed in ({"run_id": uuid4()}, {"live_refs": set()}, {"pseudonymization_enabled": not privacy},
                    {"model": model.model_copy(update={"model_id": "other"})},
                    {"provider": provider.model_copy(update={"config": {"api_type": api, "base_url": "https://other.test/v1"}})}):
        other = await ProviderService.prepare_request(**(options | changed))
        expected = serialize(other.for_compaction(3, set()).request)[key]
        assert serialize(other.for_compaction(3, set(), **proof).request)[key] == expected


async def test_privacy_drops_authority_for_serializer_omitted_fields() -> None:
    provider = LlmProviderConfig(
        name="Public", adapter_type="openai-compatible",
        config={"base_url": "http://public.test/v1", "api_type": "responses"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="public-model")
    key = b"r" * 32
    marker = service_module.RequestPseudonymizer(key=key).protect_text("omitted@example.com")
    prepared = await ProviderService.prepare_request(
        provider=provider, model=model, tools=[], pseudonymization_key=key, messages=[{
            "role": "system", "content": "System",
            "tool_calls": [{"id": "omitted", "name": "read", "arguments": {
                "contact": "omitted@example.com",
            }}],
        }, {"role": "user", "content": marker}],
    )
    assert "tool_calls" not in prepared.request.messages[0]
    assert prepared.pseudonymizer is not None
    with pytest.raises(service_module.PseudonymizationError):
        prepared.pseudonymizer.restore_value({"recipient": marker})


async def test_public_complete_rejects_unknown_pseudonym_marker(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Public",
        adapter_type="openai-compatible",
        config={"base_url": "http://public.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="public-model")

    async def fake_chat_completions(**kwargs):
        protected = kwargs["request"].messages[-1]["content"]
        marker = re.search(r"\[\[MLP_[A-F0-9]{32}\]\]", protected)
        assert marker is not None
        unknown_marker = marker.group()[:-2] + "UNKNOWN]]"
        return ProviderResult(
            content="",
            tool_calls=[
                ToolCall(
                    id="call-1",
                    name="send_mail",
                    arguments={"address": unknown_marker},
                )
            ],
        )

    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    with pytest.raises(service_module.UnresolvedToolPlaceholder) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=model,
            messages=[{"role": "user", "content": "Schreibe an anna@example.com"}],
            tools=[],
        )

    assert exc_info.value.code == "privacy.pseudonymizationFailed"
    assert exc_info.value.provider_error_diagnostic == {"toolCallNumber": 1, "placeholderReason": "malformed"}


async def test_public_complete_warns_and_continues_for_unknown_visible_marker(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(
        name="Public",
        adapter_type="openai-compatible",
        config={"base_url": "http://public.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="public-model")
    streamed = []
    reasoned = []
    warning = AsyncMock()

    async def fake_chat_completions(**kwargs):
        protected = kwargs["request"].messages[-1]["content"]
        marker = re.search(r"\[\[MLP_[A-F0-9]{32}\]\]", protected)
        assert marker is not None
        unknown = marker.group()[:-2] + "UNKNOWN]]"
        await kwargs["on_delta"]("Kontakt: " + unknown)
        await kwargs["on_reasoning"]("Pruefe " + unknown, "summary")
        return ProviderResult(
            content="Antwort an " + unknown,
            reasoning=PublicReasoning(text="Gedanke zu " + unknown),
        )

    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Schreibe an anna@example.com"}],
        tools=[],
        on_delta=lambda text: _append_async(streamed, text),
        on_reasoning=lambda text, kind: _append_async(reasoned, (text, kind)),
        on_warning=warning,
    )

    assert "".join(streamed) == "Kontakt: [...]"
    assert reasoned == [("Pruefe [...]", "summary")]
    assert result.content == "Antwort an [...]"
    assert result.reasoning is not None
    assert result.reasoning.text == "Gedanke zu [...]"
    warning.assert_awaited_once_with("privacy.placeholderRestorationIncomplete")


async def _append_async(items: list, value) -> None:
    items.append(value)


@pytest.mark.parametrize("suffix, service_tier", [
    ("", None), ("-fast", "priority"), ("-ultrafast", "ultrafast"),
])
async def test_codex_complete_uses_subscription_compatible_responses_payload(
    monkeypatch, suffix, service_tier,
) -> None:
    credential_id = uuid4()
    credential = SimpleNamespace(user_id=None)
    provider = LlmProviderConfig(
        name="Codex",
        adapter_type="openai-codex",
        credential_id=credential_id,
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id=f"openai-codex/gpt-6.1-sol{suffix}",
        supports_parallel_tool_calls=True,
        discovery_metadata={
            "default_reasoning_effort": "low",
            "reasoning_efforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
            **({"api_model_id": "gpt-6.1-sol", "service_tier": service_tier} if suffix else {}),
        },
        config={"temperature": 0.5},
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    payload = {
        "access": "access",
        "refresh": "refresh",
        "account_id": "account",
    }
    captured = {}
    turn_state = ProviderTurnState()

    async def fake_responses_api(**kwargs):
        captured.clear()
        captured.update(kwargs)
        captured["body"] = _responses_body(
            kwargs["request"], kwargs.get("extra_body")
        )
        kwargs["on_response_headers"]({"x-codex-turn-state": "opaque-turn-token"})
        return ProviderResult(content="OK")

    monkeypatch.setattr(
        service_module,
        "refresh_codex_credential",
        AsyncMock(return_value=payload),
    )
    monkeypatch.setattr(service_module, "responses_api", fake_responses_api)

    result = await ProviderService.complete(
        db,
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[{"name": "read_file", "parameters": {}}],
        max_output_tokens=1_024,
        prompt_cache_key="session-1",
        turn_state=turn_state,
    )

    request = captured["request"]
    assert result.content == "OK"
    assert captured["body"]["model"] == "gpt-6.1-sol"
    assert {key: value for key, value in captured["body"].items() if key == "service_tier"} == (
        {"service_tier": service_tier} if service_tier else {}
    )
    assert request.max_output_tokens is None
    budget = result.provider_data["output_budget"]
    assert budget["allocatedOutputTokens"] == 1_024
    assert budget["transmittedMaxOutputTokens"] is None
    assert request.temperature is None
    assert request.tools == [{"name": "read_file", "parameters": {}}]
    assert request.supports_parallel_tool_calls is True
    assert request.prompt_cache_key == "session-1"
    assert "extra_body" not in captured
    assert "max_output_tokens" not in captured["body"]
    assert "temperature" not in captured["body"]
    assert "text" not in captured["body"]
    assert captured["body"]["prompt_cache_key"] == "session-1"
    assert captured["headers"]["session-id"] == "session-1"
    assert "x-codex-turn-state" not in captured["headers"]
    assert captured["body"]["reasoning"]["effort"] == "low"

    from mato_loop_backend.agent.projection import COMPACTION_HEADINGS

    with monkeypatch.context() as patch:
        patch.setattr("mato_loop_backend.agent.summarization.AsyncSessionFactory", lambda: db)
        db.__aenter__.return_value = db
        patch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
        summary = "\n".join(f"## {name}\nComplete." for name in COMPACTION_HEADINGS)
        transport = AsyncMock(return_value=ProviderResult(content=summary))
        patch.setattr(service_module, "responses_api", transport)
        chat = await ProviderService.prepare_request(provider=provider, model=model, tools=[], chat=True,
                                                     messages=[{"role": "system", "content": "History"}], prompt_cache_key="session-1")
        await AgentRuntime._summarize(
            "history", 1024, ai_settings=AiSettings(providers=[provider], models=[model]), active_model=model,
            runtime_settings=AgentRuntimeSettings(), user_id=uuid4(), background=True, turn_state=turn_state,
            prefixes=(lambda reminder: chat.for_compaction(1, set(), reminder),),
        )
        sent = transport.await_args.kwargs
        assert not sent.get("responses_websocket") and sent["headers"]["x-codex-turn-state"] == "opaque-turn-token"
        assert sent["request"].turn_state is not turn_state

    provider.websocket_enabled = False
    await ProviderService.complete(
        db,
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
        reasoning_effort="ultra",
        turn_state=turn_state,
        prompt_cache_key="session-1",
    )
    assert not captured.get("responses_websocket")
    assert captured["body"]["reasoning"]["effort"] == "ultra"
    assert captured["headers"]["x-codex-turn-state"] == "opaque-turn-token"
    payload["account_id"] = "other-account"
    await ProviderService.complete(db, provider=provider, model=model,
                                   messages=[{"role": "user", "content": "Test"}], tools=[], turn_state=turn_state,
                                   prompt_cache_key="session-1")
    assert "x-codex-turn-state" not in captured["headers"]


@pytest.mark.parametrize("privacy", [False, True])
@pytest.mark.parametrize("changed_binding", ["credential", "model", "tier"])
async def test_codex_reasoning_changes_preserve_serialized_history_across_followups(monkeypatch, privacy, changed_binding):
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", credential_id=uuid4(), pseudonymization_enabled=privacy)
    model = ModelConfig(provider_id=provider.id, model_id="openai-codex/gpt-6.1-sol", discovery_metadata={
        "default_reasoning_effort": "low", "reasoning_efforts": ["low", "high"], "supports_reasoning_effort_updates": True,
    })
    monkeypatch.setattr(service_module, "refresh_codex_credential", AsyncMock(return_value={"access": "access", "account_id": "account"}))
    bodies = []
    async def response(**kwargs):
        bodies.append(_responses_body(kwargs["request"]))
        return ProviderResult(content="OK")
    monkeypatch.setattr(service_module, "responses_api", response)
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = SimpleNamespace(user_id=None)
    messages = [{"role": "user", "content": "Start"}]
    for effort in ("low", "high", "high", "low"):
        result = await ProviderService.complete(db, provider=provider, model=model, messages=messages, tools=[],
            reasoning_effort=effort, pseudonymization_key=b"c" * 32)
        messages += [{"role": "assistant", "content": result.content,
                      "provider_data": json.loads(json.dumps(result.provider_data, sort_keys=True))},
                     message_dict(Message(id=uuid4(), role="assistant", content="Update", attachments=[],
                                          provider_data={"_matoloop": {"origin": "host", "subagentResults": {"tasks": []}}})),
                     {"role": "user", "content": "Continue"}]

    async def prepare(effort):
        return await ProviderService.prepare_request(provider=provider, model=model, messages=messages, tools=[],
                                                     reasoning_effort=effort, pseudonymization_key=b"c" * 32)

    # Neither a cancellation nor a correction during streaming has a completed provider result.
    run = AgentRun(id=uuid4(), session_id=uuid4())
    db.scalars.return_value = Mock(all=lambda: [])
    monkeypatch.setattr(run_events, "publish", AsyncMock())
    for effort, continuation in (("high", False), ("low", True)):
        prepared = await prepare(effort)
        bodies.append(_responses_body(prepared.request))
        draft = _VisibleResponse(content_parts=["Partial"], reasoning_configuration=prepared.reasoning_configuration)
        if continuation:
            await AgentRuntime._resume_continuation(db, run, draft)
            partial = db.add.call_args.args[0]
            assert draft.reasoning_configuration is None
        else:
            partial = AgentRuntime._interrupted_message(run, draft)
        partial.id = uuid4()
        messages.extend([message_dict(partial), {"role": "user", "content": "Continue"}])
    # Stopping before dispatch or after committing a tool call inserts only a
    # host marker. Neither a fresh draft nor a reset one can supply a scope.
    for stopped in (_VisibleResponse(), draft):
        bodies.append(_responses_body((await prepare("low")).request))
        marker = AgentRuntime._interrupted_message(run, stopped)
        marker.id = uuid4()
        messages.extend([message_dict(marker), {"role": "user", "content": "Continue"}])
    bodies.append(_responses_body((await prepare("low")).request))
    assert all(after["reasoning"] == before["reasoning"] and
               json.dumps(after["input"][:len(before["input"])], sort_keys=True) == json.dumps(before["input"], sort_keys=True)
               for before, after in zip(bodies, bodies[1:], strict=False))
    assert [item["reasoning"]["effort"] for item in bodies[-1]["input"] if item.get("type") == "configuration_update"] == [
        "high", "low", "high", "low",
    ]
    original_credential = provider.credential_id
    unknown = AgentRuntime._interrupted_message(run, _VisibleResponse(model_requested=True))
    unknown.id = uuid4()
    messages.append(message_dict(unknown))
    assert not (await prepare("low")).request.configuration_updates
    messages.pop()
    if changed_binding == "credential":
        provider.credential_id = uuid4()
    elif changed_binding == "model":
        model.model_id = "openai-codex/gpt-6-astra"
    else:
        model.discovery_metadata["service_tier"] = "priority"
    prepared = await prepare("high")
    assert (prepared.request.reasoning_effort, prepared.request.configuration_updates) == (ReasoningEffort.HIGH, {})
    if changed_binding == "credential":
        draft = _VisibleResponse(reasoning_configuration=prepared.reasoning_configuration)
        messages.append(message_dict(AgentRuntime._interrupted_message(run, draft)))
        provider.credential_id = original_credential
        assert not (await prepare("high")).request.configuration_updates


@pytest.mark.parametrize("role", ["user", "tool"])
async def test_complete_marks_images_without_opening_storage_for_text_models(
    monkeypatch, role,
) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="text-only", supports_image_input=False)
    captured = {}

    def fail_storage():
        raise AssertionError("AttachmentService must not be opened")

    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(content="OK")

    monkeypatch.setattr(service_module, "AttachmentService", fail_storage)
    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[
            {
                "role": role,
                "content": "Screenshot",
                "tool_call_id": "call-1",
                "attachments": [
                    _attachment_reference(
                        uuid4(),
                        "attachments/00000000-0000-4000-8000-000000000000/missing.png",
                        _png_bytes(),
                        category="user_upload",
                    )
                ],
            }
        ],
        tools=[],
    )

    request = captured["request"]
    assert "attachments" not in request.messages[-1]
    assert request.media == []
    assert request.messages[-1]["content"] == (
        "Screenshot\n\n[Image content unavailable to this model. Only image metadata is available.]"
    )


async def test_complete_materializes_valid_image_without_leaking_storage_key(
    monkeypatch, tmp_path: Path
) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="vision", supports_image_input=True)
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    data = _png_bytes()
    root_files = RootFileService(session_id, session_storage=sessions)
    revision = root_files.create_output_file("image.png", data)
    attachment = _attachment_reference(
        session_id,
        None,
        data,
        category="user_upload",
        file_root_id=session_id,
        file_id=revision.file_id,
        file_revision=revision.revision,
        file_path=revision.path,
    )
    captured = {}
    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(content="OK")

    monkeypatch.setattr(
        service_module, "AttachmentService", lambda: AttachmentService(sessions)
    )
    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[
            {
                "role": "tool",
                "content": "Screenshot",
                "tool_call_id": "call-1",
                "attachments": [attachment],
            }
        ],
        tools=[],
    )

    request = captured["request"]
    assert request.media[0].status == "ready"
    assert request.media[0].data_url is not None
    assert base64.b64decode(request.media[0].data_url.split(",", 1)[1]) == data
    assert revision.path not in repr(request.messages)
    assert revision.path not in repr(request.media)


async def test_selected_media_requires_model_and_transport_support(monkeypatch, tmp_path):
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    files = RootFileService(session_id, session_storage=sessions)
    monkeypatch.setattr(service_module, "AttachmentService", lambda: AttachmentService(sessions))
    buffer = BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\0\0" * 80)
    wav, pdf = buffer.getvalue(), pdf_bytes()
    attachments = []
    for kind, mime, filename, data in (
        ("audio", "audio/wav", "clip.wav", wav),
        ("video", "video/mp4", "movie.mp4", b"video"),
        ("document", "application/pdf", "private.pdf", pdf),
        ("document", document_mime_type("docx"), "private.docx", document_bytes("docx")),
    ):
        revision = files.create_output_file(filename, data)
        attachments.append({
            "id": str(uuid4()), "kind": kind, "mime_type": mime, "filename": filename, "duration_ms": 10,
            "session_id": str(session_id), "file_root_id": str(session_id), "file_id": str(revision.file_id),
            "file_revision": revision.revision, "size_bytes": revision.size_bytes, "sha256": revision.sha256,
        })
    messages = [{"role": "user", "content": "Inspect", "attachments": attachments}]
    selected = select_provider_media(messages, modalities=frozenset({"pdf", "video", "audio", "office"}))

    async def prepare(adapter, *modalities, config=None):
        provider = LlmProviderConfig(name="Test", adapter_type=adapter, pseudonymization_enabled=False, config=config or {})
        model = ModelConfig(provider_id=provider.id, model_id="test", input_modalities={"text", *modalities})
        return await ProviderService.prepare_request(
            provider=provider, model=model, messages=messages, tools=[], selected_media=selected,
        )

    assert not (await prepare("anthropic", "image")).has_media
    native = await prepare("anthropic", "pdf")
    block = anthropic.messages_body(native.request)["messages"][0]["content"][-1]
    assert block["type"] == "document" and block["source"] == {
        "type": "base64", "media_type": "application/pdf", "data": base64.b64encode(pdf).decode(),
    }
    assert 8192 < native.estimated_input_tokens < 8400
    codex = await prepare("openai-codex", "audio", "video", "pdf")
    assert _responses_body(codex.request)["input"][-1]["content"][-1] == {
        "type": "input_audio", "audio_url": "data:audio/wav;base64," + base64.b64encode(wav).decode(),
    }
    chat = await prepare("openai-compatible", "audio", "video", "pdf")
    assert [part["type"] for part in _chat_body(chat.request)["messages"][-1]["content"]] == [
        "text", "input_audio", "video_url", "file",
    ]
    documents = await prepare("openai-compatible", "pdf", "office", config={"api_type": "responses"})
    assert [part["filename"] for part in _responses_body(documents.request)["input"][-1]["content"]
            if part["type"] == "input_file"] == ["document.pdf", "document.docx"]


async def test_projection_rejects_stale_image_without_substituting_current_bytes(
    monkeypatch, tmp_path: Path
) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    root_files = RootFileService(session_id, session_storage=sessions)
    data = _png_bytes()
    revision = root_files.create_output_file("image.png", data)
    newer_buffer = BytesIO()
    Image.new("RGB", (2, 2), (90, 80, 70)).save(newer_buffer, format="PNG")
    newer_data = newer_buffer.getvalue()
    reference = _attachment_reference(
        session_id,
        None,
        data,
        category="generated",
        file_root_id=session_id,
        file_id=revision.file_id,
        file_revision=revision.revision,
        file_path=revision.path,
    )
    monkeypatch.setattr(
        service_module, "AttachmentService", lambda: AttachmentService(sessions)
    )

    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="vision", supports_image_input=True)
    options = dict(provider=provider, model=model, tools=[], chat=True, run_id=uuid4(), image_encodings={})
    messages = [{"role": "tool", "tool_call_id": "call-1", "content": "Screenshot", "attachments": [reference]}]
    validate = Mock(wraps=service_module.validate_image)
    monkeypatch.setattr(service_module, "validate_image", validate)
    first = await ProviderService.prepare_request(messages=messages, **options)
    messages.insert(0, {"role": "system", "content": "Guidance"})
    second = await ProviderService.prepare_request(messages=messages, prepared_request=first, **options)
    assert second.request.media[0].data_url == first.request.media[0].data_url is not None
    assert validate.call_count == 1

    root_files.append_output_revision(revision.file_id, newer_data)
    stale = await ProviderService.prepare_request(messages=messages[1:], prepared_request=second, **options)
    assert stale.request.media[0].status == "unavailable"
    assert stale.request.media[0].data_url is None


async def test_complete_uses_unavailable_marker_for_missing_attachment_file(
    monkeypatch, tmp_path: Path
) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        config={"base_url": "http://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="vision", supports_image_input=True)
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    data = _png_bytes()
    captured = {}

    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(content="OK")

    monkeypatch.setattr(
        service_module, "AttachmentService", lambda: AttachmentService(sessions)
    )
    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[
            {
                "role": "tool",
                "content": "Screenshot",
                "tool_call_id": "call-1",
                "attachments": [
                    _attachment_reference(
                        session_id,
                        "attachments/00000000-0000-4000-8000-000000000000/missing.png",
                        data,
                        category="user_upload",
                    )
                ],
            }
        ],
        tools=[],
    )

    request = captured["request"]
    assert request.media[0].status == "unavailable"
    assert request.media[0].data_url is None


async def test_projection_keeps_verified_user_uploads_at_their_source_turns(
    monkeypatch, tmp_path: Path
) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    root_files = RootFileService(session_id, session_storage=sessions)
    old_data = _png_bytes()
    current_buffer = BytesIO()
    Image.new("RGB", (2, 2), (90, 80, 70)).save(current_buffer, format="PNG")
    current_data = current_buffer.getvalue()
    old_revision = root_files.create_output_file("old.png", old_data)
    current_revision = root_files.create_output_file("current.png", current_data)
    monkeypatch.setattr(
        service_module, "AttachmentService", lambda: AttachmentService(sessions)
    )

    projected, media = await service_module._provider_projection(
        [
            {
                "role": "user",
                "content": "Alte Nachricht",
                "attachments": [
                    _attachment_reference(
                        session_id,
                        None,
                        old_data,
                        filename="old.png",
                        file_root_id=session_id,
                        file_id=old_revision.file_id,
                        file_revision=1,
                        file_path=old_revision.path,
                    )
                ],
            },
            {
                "role": "user",
                "content": "Aktuelles Bild",
                "attachments": [
                    _attachment_reference(
                        session_id,
                        None,
                        current_data,
                        filename="current.png",
                        file_root_id=session_id,
                        file_id=current_revision.file_id,
                        file_revision=1,
                        file_path=current_revision.path,
                    )
                ],
            },
        ],
        modalities=frozenset({"image"}),
    )

    assert all("attachments" not in message for message in projected)
    assert {item.message_index: base64.b64decode(item.data_url.split(",", 1)[1]) for item in media} == {
        0: old_data, 1: current_data,
    }


async def test_projection_accepts_bounded_transient_images() -> None:
    data = _png_bytes()

    projected, media = await service_module._provider_projection(
        [{"role": "user", "content": "PDF page 1"}],
        modalities=frozenset({"image"}),
        media_inputs=[ProviderMediaInput(0, data, "image/png")],
    )

    assert projected == [{"role": "user", "content": "PDF page 1"}]
    assert len(media) == 1
    assert media[0].message_index == 0
    assert base64.b64decode(media[0].data_url.split(",", 1)[1]) == data

    with pytest.raises(ProviderError) as exc_info:
        await service_module._provider_projection(
            [{"role": "user", "content": "Frames"}],
            modalities=frozenset({"image"}),
            media_inputs=[
                ProviderMediaInput(0, data, "image/png")
                for _ in range(service_module.MAX_PROVIDER_IMAGES + 1)
            ],
        )
    assert exc_info.value.public_code == "provider.imageLimitExceeded"
    assert exc_info.value.params == {"maxImages": service_module.MAX_PROVIDER_IMAGES}


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
async def test_projection_combines_persisted_and_direct_images_with_shared_limits(monkeypatch, api_type):
    data = _png_bytes()
    reference = _attachment_reference(uuid4(), "reference.png", data)
    data_url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    monkeypatch.setattr(service_module, "_read_media_sources", lambda refs: [data] * len(refs))
    messages = [
        {"role": "user", "content": "Compare this reference.", "attachments": [reference]},
        {"role": "assistant", "content": "Ephemeral tool-result image; not saved."},
    ]
    original = deepcopy(messages)
    image = ProviderMediaInput(1, data, "image/png")
    provider = LlmProviderConfig(
        name="Test", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://llm.test/v1", "api_type": api_type},
    )
    model = ModelConfig(provider_id=provider.id, model_id="vision", supports_image_input=True)
    options = dict(provider=provider, model=model, messages=messages, tools=[], media_inputs=[image])
    prepared = await ProviderService.prepare_request(**options)
    assert [(item.message_index, item.data_url) for item in prepared.request.media] == [
        (0, data_url), (1, data_url),
    ]
    transport = AsyncMock(return_value=ProviderResult(content="Compared."))
    monkeypatch.setattr(service_module, "responses_api" if api_type == "responses" else "chat_completions", transport)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), **options, safety_reserve_tokens=0,
        estimated_input_tokens=prepared.estimated_input_tokens,
    )
    assert transport.await_args.kwargs["request"].media == prepared.request.media
    assert result.provider_data["output_budget"]["finalEstimatedInputTokens"] == prepared.estimated_input_tokens
    assert messages == original
    with pytest.raises(ProviderError) as error:
        await ProviderService.prepare_request(**{**options, "media_inputs": [image] * 8})
    assert error.value.code == "provider.imageLimitExceeded"
    monkeypatch.setattr(service_module, "MAX_PROVIDER_IMAGE_BYTES", len(data) * 2 - 1)
    with pytest.raises(ProviderError) as error:
        await ProviderService.prepare_request(**options)
    assert error.value.code == "provider.responseTooLarge"
    monkeypatch.setattr(service_module, "MAX_PROVIDER_IMAGE_BYTES", len(data) * 2)
    with pytest.raises(ProviderError) as error:
        await ProviderService.prepare_request(**{
            **options, "media_inputs": [replace(image, message_index=len(messages))],
        })
    assert error.value.code == "provider.configurationInvalid"
    with pytest.raises(ProviderError) as error:
        await ProviderService.prepare_request(**{
            **options, "media_inputs": [replace(image, data=b"invalid")],
        })
    assert error.value.code == "provider.invalidResponse"
    text_only = await ProviderService.prepare_request(**{
        **options, "model": model.model_copy(update={"input_modalities": {ModelInputModality.TEXT}}),
    })
    assert text_only.request.media == []
    assert all(
        message["content"].endswith(
            "[Image content unavailable to this model. Only image metadata is available.]"
        )
        for message in text_only.request.messages
    )
    assert messages == original


async def test_projection_accepts_and_downsizes_mpo_images_for_provider() -> None:
    buffer = BytesIO()
    Image.new("RGB", (3000, 2000), (10, 20, 30)).save(
        buffer,
        format="MPO",
        save_all=True,
        append_images=[Image.new("RGB", (3, 2), (30, 20, 10))],
    )

    _projected, media = await service_module._provider_projection(
        [{"role": "user", "content": "Großes Bild"}],
        modalities=frozenset({"image"}),
        media_inputs=[ProviderMediaInput(0, buffer.getvalue(), "image/jpeg")],
    )

    normalized = base64.b64decode(media[0].data_url.split(",", 1)[1])
    with Image.open(BytesIO(normalized)) as image:
        assert image.format == "JPEG"
        assert image.size == (2048, 1365)
    assert len(normalized) <= service_module._MODEL_IMAGE_MAX_BYTES


@pytest.mark.parametrize("supports_image_input", [True, False])
async def test_evicted_image_is_not_reactivated_by_text_or_legacy_tool_output(monkeypatch, supports_image_input):
    reference = _attachment_reference(uuid4(), "attachments/scan.png", _png_bytes(), filename="scan.png")
    reference["media_evicted"] = True
    read = Mock(side_effect=AssertionError("Unexpected image access"))
    monkeypatch.setattr(service_module, "_read_media_sources", read)
    _, media = await service_module._provider_projection(
        [
            {"role": "user", "content": "Upload", "attachments": [reference]},
            {"role": "user", "content": f"scan.png {reference['file_path']} {reference['id']}"},
            {"role": "assistant", "tool_calls": [{"id": "r", "name": "read", "arguments": {}}]},
            {"role": "tool", "tool_call_id": "r", "content": json.dumps({"imageAttachment": {"id": reference["id"]}})},
        ],
        modalities=frozenset({"image"}) if supports_image_input else frozenset(),
    )
    assert not media
    read.assert_not_called()


def test_upload_byte_overflow_keeps_the_new_batch_and_images_that_fit():
    turns = [{"role": "user", "attachments": [
        {"id": f"{turn}-{index}", "kind": "image", "category": "user_upload",
         "source_order": turn, "file_revision": 1, "size_bytes": size}
        for index, size in enumerate(sizes)
    ]} for turn, sizes in enumerate(((6,), (2,), (1, 3)))]
    followup = [*turns[1:], {"role": "user", "content": "continue"}]

    assert [
        [item.attachment["id"] for item in select_provider_media(history, max_bytes=10)]
        for history in (turns, followup)
    ] == [["1-0", "2-0", "2-1"], ["1-0", "2-0", "2-1"]]


def test_openscad_reference_budget_reserves_one_place_for_the_contact_sheet():
    references = [_attachment_reference(uuid4(), f"attachments/{i}.png", _png_bytes()) for i in range(8)]
    selected = select_provider_media(
        [{"role": "user", "attachments": references}], max_items=7,
        allowed_categories=frozenset({"user_upload", "downloaded"}),
    )
    assert [item.attachment for item in selected] == references[:7]


async def test_public_target_materializes_authorized_private_image(monkeypatch) -> None:
    private_reference = _attachment_reference(
        uuid4(),
        f"attachments/{uuid4()}/private.png",
        _png_bytes(),
        trust_level=TrustLevel.PRIVATE,
    )

    read = Mock(return_value=[_png_bytes()])
    monkeypatch.setattr(service_module, "_read_media_sources", read)

    _projected, media = await service_module._provider_projection(
        [
            {"role": "system", "content": "System"},
            {"role": "user", "content": private_reference["id"], "attachments": [private_reference]},
        ],
        modalities=frozenset({"image"}),
    )

    assert len(media) == 1
    assert media[0].status == "ready"
    assert media[0].data_url == "data:image/png;base64," + base64.b64encode(_png_bytes()).decode()
    read.assert_called_once_with([private_reference])


async def test_public_target_materializes_authorized_image_without_trust_label(monkeypatch) -> None:
    reference = _attachment_reference(
        uuid4(), f"attachments/{uuid4()}/unknown.png", _png_bytes()
    )
    reference.pop("trust_level")

    monkeypatch.setattr(service_module, "_read_media_sources", lambda refs: [_png_bytes()] * len(refs))

    _projected, media = await service_module._provider_projection(
        [
            {"role": "system", "content": "System"},
            {"role": "user", "content": reference["id"], "attachments": [reference]},
        ],
        modalities=frozenset({"image"}),
    )

    assert media[0].status == "ready"
    assert media[0].data_url == "data:image/png;base64," + base64.b64encode(_png_bytes()).decode()


async def test_private_target_can_read_private_image(monkeypatch, tmp_path: Path) -> None:
    session_id = uuid4()
    sessions = SessionStorage(tmp_path / "sessions")
    sessions.provision(session_id)
    data = _png_bytes()
    revision = RootFileService(
        session_id, session_storage=sessions
    ).create_output_file("private.png", data)
    monkeypatch.setattr(
        service_module, "AttachmentService", lambda: AttachmentService(sessions)
    )

    _projected, media = await service_module._provider_projection(
        [
            {
                "role": "user",
                "content": "Privates Bild",
                "attachments": [
                    _attachment_reference(
                        session_id,
                        None,
                        data,
                        trust_level=TrustLevel.PRIVATE,
                        file_root_id=session_id,
                        file_id=revision.file_id,
                        file_revision=revision.revision,
                        file_path=revision.path,
                    )
                ],
            }
        ],
        modalities=frozenset({"image"}),
    )

    assert media[0].status == "ready"
    assert base64.b64decode(media[0].data_url.split(",", 1)[1]) == data


async def test_internal_file_path_never_reaches_openai_payload(monkeypatch) -> None:
    file_path = f"attachments/{uuid4()}/secret.png"
    reference = _attachment_reference(uuid4(), file_path, _png_bytes())
    monkeypatch.setattr(service_module, "_read_media_sources", lambda refs: [_png_bytes()] * len(refs))

    projected, media = await service_module._provider_projection(
        [{"role": "user", "content": "Bild", "attachments": [reference]}],
        modalities=frozenset({"image"}),
    )
    request = service_module.ProviderRequest(
        model="vision", messages=projected, media=media
    )
    payload = json.dumps(
        {"chat": _chat_body(request), "responses": _responses_body(request)}
    )

    assert file_path not in payload
    assert "storage_path" not in payload
    assert "data:image/png" in payload


async def test_media_selection_precedes_pseudonymization(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Public",
        adapter_type="openai-compatible",
        config={"base_url": "http://public.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="vision", supports_image_input=True)
    attachment_id = uuid4()
    reference = _attachment_reference(
        uuid4(),
        f"attachments/{attachment_id}/anna@example.com.png",
        _png_bytes(),
        attachment_id=attachment_id,
        filename="anna@example.com.png",
    )
    captured = {}

    class ReplacingPseudonymizer(service_module.RequestPseudonymizer):
        def protect_messages(self, messages, **kwargs):
            assert all("attachments" not in message for message in messages)
            return [
                {**message, "content": str(message.get("content") or "").replace("anna@example.com", "PERSON")}
                for message in messages
            ]

        def restore_text(self, text, **_kwargs):
            return text

        def restore_value(self, value):
            return value

    async def fake_chat_completions(**kwargs):
        captured.update(kwargs)
        return ProviderResult(content="OK")

    monkeypatch.setattr(service_module, "RequestPseudonymizer", ReplacingPseudonymizer)
    monkeypatch.setattr(service_module, "_read_media_sources", lambda refs: [_png_bytes()] * len(refs))
    monkeypatch.setattr(service_module, "chat_completions", fake_chat_completions)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[
            {"role": "system", "content": "System"},
            {"role": "user", "content": "Zeige anna@example.com.png", "attachments": [reference]},
        ],
        tools=[],
        target_trust_level=TrustLevel.PUBLIC,
        pseudonymization_enabled=True,
    )

    request = captured["request"]
    assert request.media[0].status == "ready"
    assert "anna@example.com" not in request.messages[1]["content"]


async def test_transient_errors_use_retry_after(monkeypatch) -> None:
    operation = AsyncMock(
        side_effect=[
            ProviderError("rate limited", status_code=429, retry_after=1.5),
            ProviderResult(content="OK"),
        ]
    )
    sleep = AsyncMock()
    monkeypatch.setattr(service_module.asyncio, "sleep", sleep)

    result = await _with_retries(operation)

    assert result.content == "OK"
    assert operation.await_count == 2
    sleep.assert_awaited_once_with(1.5)


async def test_transient_errors_use_increasing_delays_and_report_attempts(
    monkeypatch,
) -> None:
    operation = AsyncMock(
        side_effect=[
            ProviderError("temporary", status_code=503),
            ProviderError("temporary", status_code=503),
            ProviderResult(content="OK"),
        ]
    )
    events = []
    sleep = AsyncMock(side_effect=lambda delay: events.append(("sleep", delay)))
    on_retry = AsyncMock(
        side_effect=lambda attempt, _total, _status, _code, _delay: events.append(
            ("retry", attempt)
        )
    )
    monkeypatch.setattr(service_module.asyncio, "sleep", sleep)

    result = await _with_retries(operation, on_retry=on_retry)

    assert result.content == "OK"
    assert operation.await_count == 3
    assert [item.args for item in sleep.await_args_list] == [(2.0,), (5.0,)]
    assert [item.args for item in on_retry.await_args_list] == [
        (2, 3, 503, "provider.unavailable", 2.0),
        (3, 3, 503, "provider.unavailable", 5.0),
    ]
    assert events == [("retry", 2), ("sleep", 2.0), ("retry", 3), ("sleep", 5.0)]


async def test_non_transient_error_is_not_retried() -> None:
    operation = AsyncMock(side_effect=ProviderError("bad request", status_code=400))

    with pytest.raises(ProviderError):
        await _with_retries(operation)

    operation.assert_awaited_once()


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("websocket", [False, True])
async def test_responses_disconnect_stops_after_backoff_or_cancellation(monkeypatch, cancel, websocket):
    operation = AsyncMock(side_effect=ProviderError("interrupted", code="provider.connectionInterrupted"))
    sleep = AsyncMock(side_effect=asyncio.CancelledError if cancel else None)
    monkeypatch.setattr(service_module.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError if cancel else ProviderError):
        await _with_retries(operation, codex_turn=not websocket, used_responses_websocket=lambda: websocket)
    assert ([c.args[0] for c in sleep.await_args_list], operation.await_count) == (([2], 1) if cancel else ([2, 5, 10], 4))


async def test_transient_error_is_not_retried_after_stream_output() -> None:
    operation = AsyncMock(side_effect=ProviderError("stream interrupted", status_code=503))

    with pytest.raises(ProviderError):
        await _with_retries(operation, can_retry=lambda: False)

    operation.assert_awaited_once()


async def test_transport_freezes_context_before_interrupted_stream(monkeypatch):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible",
                                config={"base_url": "https://local.test/v1"}, pseudonymization_enabled=False)
    freeze = AsyncMock()

    async def transport(*, on_delta, **kwargs):
        freeze.assert_awaited_once()
        await on_delta("Partial response")
        raise asyncio.CancelledError

    monkeypatch.setattr(service_module, "chat_completions", transport)
    on_delta = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), provider=provider, model=ModelConfig(provider_id=provider.id, model_id="test"),
            messages=[{"role": "user", "content": "Start"}], tools=[], before_transport=freeze, on_delta=on_delta,
        )
    on_delta.assert_awaited_once_with("Partial response")


@pytest.mark.parametrize(("model_fields", "capabilities", "features"), [
    ({}, {ModelCapability.CHAT}, {}),
    ({"capabilities": {
        "chat_completion": True, "completion": False, "embeddings": False,
        "fine_tune": False, "inference": True,
    }}, {ModelCapability.CHAT}, {}),
    ({"capabilities": {"function_calling": True, "vision": True}}, {ModelCapability.CHAT},
     {"supports_tools": True, "supports_image_input": True}),
    ({"capabilities": {
        "chat": True, "tools": True, "reasoning": True,
        "image_generation": False, "reasoning_efforts": None,
    }}, {ModelCapability.CHAT}, {"supports_tools": True, "supports_reasoning": True}),
    ({"capabilities": {
        "image_generation": True, "image_to_image": True, "vision": True,
    }}, {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}, {"supports_image_input": True}),
    ({"capabilities": ["image_generation", "image_to_image", "vision", "unknown"]},
     {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}, {}),
    ({"capabilities": {"vision": True, "image_to_image": False}}, set(), {"supports_image_input": True}),
])
async def test_discovery_gets_models_with_auth_and_preserves_opaque_ids(
    monkeypatch, model_fields, capabilities, features,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "https://provider.test/v1/models"
        assert request.headers["Authorization"] == "Bearer secret-key"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "vendor/model:version@2026-07",
                        "object": "model",
                        "owned_by": "vendor",
                        **model_fields,
                    }
                ],
                "extra": True,
            },
        )

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    result = await discover_models(
        base_url="https://provider.test/v1/",
        api_key="secret-key",
    )

    assert result[0].id == "vendor/model:version@2026-07"
    assert result[0].capabilities == capabilities
    assert result[0].metadata == {"object": "model", "owned_by": "vendor", **features}


@pytest.mark.parametrize(
    ("status_code", "expected_code"),
    [(401, "provider.authenticationFailed"), (404, "provider.endpointNotFound")],
)
async def test_discovery_maps_http_errors(
    monkeypatch, status_code: int, expected_code: str
) -> None:
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _request: httpx.Response(status_code))
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ProviderError) as exc_info:
        await discover_models(base_url="https://provider.test/v1", api_key=None)

    assert exc_info.value.public_code == expected_code


async def test_discovery_rejects_invalid_model_payload(monkeypatch) -> None:
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"data": [{"name": "missing id"}]})
    )
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ProviderError) as exc_info:
        await discover_models(base_url="https://provider.test/v1", api_key=None)

    assert exc_info.value.public_code == "provider.invalidResponse"


async def test_discovery_maps_network_errors(monkeypatch) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(fail)
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ProviderError) as exc_info:
        await discover_models(base_url="https://provider.test/v1", api_key=None)

    assert exc_info.value.public_code == "provider.unavailable"


async def test_provider_discovery_uses_stored_api_key(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        credential_id=uuid4(),
        config={"base_url": "https://provider.test/v1"},
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = SimpleNamespace(user_id=None)
    monkeypatch.setattr(service_module, "read_credential", lambda _credential: {"api_key": "stored"})
    remote_discovery = AsyncMock(return_value=[])
    monkeypatch.setattr(service_module.openai_compatible, "discover_models", remote_discovery)

    await ProviderService.discover_models(db, provider=provider)

    remote_discovery.assert_awaited_once_with(
        base_url="https://provider.test/v1",
        api_key="stored",
        timeout=30,
    )


async def test_provider_discovery_uses_codex_credential(monkeypatch) -> None:
    credential_id = uuid4()
    credential = type(
        "CredentialStub",
        (),
        {
            "id": credential_id,
            "kind": "codex-oauth",
            "label": "Codex",
            "metadata_json": {},
            "user_id": None,
        },
    )()
    provider = LlmProviderConfig(
        name="Codex",
        adapter_type="openai-codex",
        credential_id=credential_id,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    payload = {"access": "access", "refresh": "refresh", "account_id": "account"}
    monkeypatch.setattr(
        service_module,
        "refresh_codex_credential",
        AsyncMock(return_value=payload),
    )
    remote_discovery = AsyncMock(return_value=[])
    monkeypatch.setattr(service_module.codex_oauth, "discover_models", remote_discovery)

    await ProviderService.discover_models(db, provider=provider)

    remote_discovery.assert_awaited_once_with(
        access_token="access",
        account_id="account",
        timeout=30,
    )


async def test_provider_discovery_requires_codex_connection() -> None:
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex")

    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.discover_models(AsyncMock(spec=AsyncSession), provider=provider)

    assert exc_info.value.public_code == "provider.notConnected"


async def test_lemonade_discovery_maps_capabilities_and_filters_missing(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://lemonade.test/v1/models"
        assert request.headers["Authorization"] == "Bearer secret"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "chat-vision",
                        "reasoning_efforts": "unknown",
                        "labels": ["Vision", "tool_calling"],
                        "recipe": " LlamaCpp ",
                        "max_output_tokens": 8192,
                        "downloaded": True,
                        "max_context_window": 8192,
                        "recipe_options": {"ctx_size": 4096},
                        "image_defaults": None,
                    },
                    {
                        "id": "image",
                        "labels": ["IMAGE", "edit"],
                        "recipe": "thenoise",
                        "downloaded": True,
                        "image_defaults": {"steps": 4, "cfg_scale": 1.0},
                    },
                    {
                        "id": "chat-parallel",
                        "reasoning_efforts": ["low", "high"],
                        "default_reasoning_effort": False,
                        "labels": [],
                        "recipe": "llamacpp",
                        "max_completion_tokens": 4096,
                        "downloaded": True,
                        "context_length": 6000,
                        "max_context_window": 12000,
                        "recipe_options": {"ctx_size": 4000},
                        "supports_parallel_tool_calls": True,
                    },
                    {
                        "id": "music",
                        "labels": [],
                        "recipe": "ACE_STEP",
                        "downloaded": True,
                    },
                    {
                        "id": "omni",
                        "labels": ["image", "tts"],
                        "recipe": "collection.omni",
                        "downloaded": True,
                    },
                    {
                        "id": "decision-only",
                        "labels": ["Classification", "SystemOne", "chat"],
                        "recipe": "llamacpp",
                        "downloaded": True,
                    },
                    {
                        "id": "nano",
                        "recipe": "loom",
                        "labels": ["chat", "custom"],
                        "max_output_tokens": 65_536,
                        "max_completion_tokens": 131_072,
                    },
                    {
                        "id": "missing",
                        "labels": ["transcription"],
                        "recipe": "whispercpp",
                        "downloaded": False,
                    },
                ]
            },
        )

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        lemonade.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    models = await lemonade.discover_models(
        base_url="https://lemonade.test/v1", api_key="secret"
    )

    assert [item.id for item in models] == [
        "chat-vision",
        "image",
        "chat-parallel",
        "music",
        "omni",
        "decision-only",
        "nano",
    ]
    assert models[0].capabilities == {ModelCapability.CHAT}
    assert models[0].metadata["supports_image_input"] is True
    assert models[0].metadata["supports_tools"] is True
    assert models[0].metadata["supports_parallel_tool_calls"] is False
    assert models[0].metadata["context_length"] == 4096
    assert models[0].metadata["max_context_window"] == 8192
    assert models[1].capabilities == {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}
    assert models[2].metadata["supports_tools"] is True
    assert models[2].metadata["supports_parallel_tool_calls"] is True
    assert models[2].metadata["context_length"] == 6000
    assert models[2].metadata["reasoning_efforts"] == ["low", "high"]
    assert models[3].capabilities == {ModelCapability.AUDIO_GENERATION}
    assert ModelCapability.CHAT not in models[4].capabilities
    assert models[5].capabilities == {ModelCapability.DECISION}
    assert models[6].capabilities == {ModelCapability.CHAT}
    assert [models[i].discovered_max_output_tokens for i in (0, 2, 6)] == [8192, 4096, 65_536]
    assert "capabilities" not in models[1].metadata


async def test_lemonade_complete_explicitly_uses_chat_completions(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Lemonade",
        adapter_type="lemonade",
        pseudonymization_enabled=False,
        config={"base_url": "http://lemonade.test/v1", "api_type": "responses"},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="chat",
        reasoning_effort="high",
    )
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    responses = AsyncMock(side_effect=AssertionError("Responses API must not be used"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "responses_api", responses)

    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
        reasoning_effort="none",
    )

    assert result.content == "OK"
    transport.assert_awaited_once()
    responses.assert_not_awaited()
    assert transport.await_args.kwargs["request"].include_usage is True
    assert transport.await_args.kwargs["request"].reasoning_effort == "none"
    assert transport.await_args.kwargs["request"].enable_thinking is False


async def test_openai_compatible_stream_requests_usage(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="OpenAI-compatible",
        adapter_type="openai-compatible",
        pseudonymization_enabled=False,
        config={"base_url": "http://provider.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
    )

    assert transport.await_args.kwargs["request"].include_usage is True


async def test_qwen_3_8_uses_medium_by_default_and_disables_thinking_cleanly(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        pseudonymization_enabled=False,
        config={"base_url": "http://provider.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="Qwen/Qwen3.8-27B")
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
    )
    request = transport.await_args.kwargs["request"]
    assert request.reasoning_effort == ReasoningEffort.MEDIUM
    assert request.enable_thinking is True

    await ProviderService.complete(
        AsyncMock(spec=AsyncSession),
        provider=provider,
        model=model,
        messages=[{"role": "user", "content": "Test"}],
        tools=[],
        reasoning_effort="none",
    )
    request = transport.await_args.kwargs["request"]
    assert request.reasoning_effort is None
    assert request.enable_thinking is False

    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=model,
            messages=[{"role": "user", "content": "Test"}],
            tools=[],
            reasoning_effort="high",
        )
    assert exc_info.value.public_code == "provider.modelCapabilityUnavailable"


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
@pytest.mark.parametrize("model_id,default", [
    ("k3.1-pro", "high"), ("k3.1-pro-highspeed", "high"),
    ("k3", "high"), ("k3-256k", "high"), ("kimi-for-coding", "max"),
])
async def test_kimi_reasoning_reaches_both_protocols_and_keeps_thinking_enabled(monkeypatch, api_type, model_id, default):
    from mato_loop_backend.api.routes.providers import _model_reasoning_options

    provider = LlmProviderConfig(
        name="Kimi Code", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://api.kimi.ai/coding/v1", "api_type": api_type},
    )
    model = ModelConfig(provider_id=provider.id, model_id=model_id)
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "responses_api", transport)
    kwargs = dict(
        provider=provider, model=model, messages=[{"role": "user", "content": "Test"}], tools=[],
    )
    await ProviderService.complete(AsyncMock(spec=AsyncSession), **kwargs)
    request = transport.await_args.kwargs["request"]
    body = _responses_body(request) if api_type == "responses" else _chat_body(request)
    assert (body["reasoning"]["effort"] if api_type == "responses" else body["reasoning_effort"]) == default
    assert _model_reasoning_options(provider, model) == ["low", "high", "max"]
    with pytest.raises(ProviderError, match="selected reasoning effort"):
        await ProviderService.complete(AsyncMock(spec=AsyncSession), reasoning_effort="none", **kwargs)


@pytest.mark.parametrize("model_id,options", [
    ("halogen-qwen3.8-flash-next", ["none", "minimal", "low", "medium", "high", "xhigh"]),
    ("gufo-flash-next", ["none", "minimal", "low", "medium", "high", "xhigh", "max"]),
])
@pytest.mark.parametrize("effort", [None, "none", "minimal", "low", "medium", "high", "xhigh", "max"])
async def test_flash_next_reasoning_options_reach_chat_transport(monkeypatch, effort, model_id, options):
    from mato_loop_backend.api.routes.providers import (
        _model_reasoning_default,
        _model_reasoning_options,
    )

    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "http://provider.test/v1", "api_type": "chat_completions"},
    )
    if effort is not None and effort not in options:
        with pytest.raises(ProviderError, match="selected reasoning effort"):
            await ProviderService.prepare_request(
                provider=provider, model=ModelConfig(provider_id=provider.id, model_id=model_id),
                messages=[], tools=[], reasoning_effort=effort,
            )
        return
    model = ModelConfig(provider_id=provider.id, model_id=model_id)
    assert _model_reasoning_default(provider, model) == "xhigh"
    assert _model_reasoning_options(provider, model) == options
    transport = AsyncMock(return_value=ProviderResult(content="OK"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    await ProviderService.complete(
        AsyncMock(spec=AsyncSession), provider=provider, model=model,
        messages=[{"role": "user", "content": "Reply with OK."}], tools=[],
        reasoning_effort=effort,
    )
    body = _chat_body(transport.await_args.kwargs["request"])
    assert body["chat_template_kwargs"] == {"enable_thinking": effort != "none"}
    if effort == "none":
        assert "reasoning_effort" not in body
    else:
        assert body["reasoning_effort"] == (effort or "xhigh")
    assert "temperature" not in body


async def test_complete_rejects_unknown_adapter_before_transport(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Unknown", adapter_type="unknown", config={"base_url": "http://unknown.test"}
    )
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    transport = AsyncMock()
    monkeypatch.setattr(service_module, "chat_completions", transport)

    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession),
            provider=provider,
            model=model,
            messages=[],
            tools=[],
        )

    assert exc_info.value.public_code == "provider.configurationInvalid"
    transport.assert_not_awaited()


@pytest.mark.parametrize(
    ("manual", "provider_cap", "helper", "expected"),
    [(None, None, None, None), (80_000, None, None, 80_000),
     (80_000, 40_000, None, 40_000), (None, 40_000, 7, 7),
     (2, 40_000, 7, 2), (None, None, 1, 1)],
)
def test_output_budget_uses_only_present_caps(manual, provider_cap, helper, expected):
    model = ModelConfig(
        provider_id=uuid4(), model_id="arbitrary",
        max_output_tokens=manual, discovered_max_output_tokens=provider_cap,
    )
    assert output_token_limit(model, helper) == expected
    assert generation_reserve(model) == min(2048, manual or 2048, provider_cap or 2048)
    assert allocate_output_tokens(model, 1000, requested=helper) == min(
        128_000 - 4096 - 1100, expected or 128_000
    )
    assert model.max_output_tokens == manual


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "100"])
@pytest.mark.parametrize("source", ["max_output_tokens", "discovered_max_output_tokens", "requested"])
def test_output_budget_rejects_invalid_caps(value, source):
    model = ModelConfig(provider_id=uuid4(), model_id="arbitrary")
    requested = None
    if source == "requested":
        requested = value
    else:
        model = model.model_copy(update={source: value})
    with pytest.raises(ProviderError) as exc_info:
        output_token_limit(model, requested)
    assert exc_info.value.public_code == "provider.configurationInvalid"


def test_output_budget_reserve_and_nonpositive_boundaries():
    model = ModelConfig(provider_id=uuid4(), model_id="arbitrary", context_window_tokens=8192)
    assert guarded_input_tokens(1) == 2
    assert allocate_output_tokens(model, 0, reserved_output_tokens=4096) == 4096
    for kwargs in (
        {"estimated_input_tokens": 1, "reserved_output_tokens": 4096},
        {"estimated_input_tokens": 4000},
        {"estimated_input_tokens": 0, "requested": 1, "reserved_output_tokens": 2},
    ):
        with pytest.raises(ProviderError) as exc_info:
            allocate_output_tokens(model, **kwargs)
        assert exc_info.value.code == "agent.contextWindowExceeded"
    assert allocate_output_tokens(model, 3722, requested=1) == 1


def test_raw_input_budget_is_exact_inverse_of_guarded_input():
    for capacity in (*range(1000), 59_392, 10_000_000):
        raw = raw_input_budget(capacity)
        assert guarded_input_tokens(raw) <= capacity
        assert guarded_input_tokens(raw + 1) > capacity
    assert raw_input_budget(59_392) == 53_992
    for invalid in (-1, True, 1.5, "100"):
        with pytest.raises(ProviderError) as exc_info:
            raw_input_budget(invalid)
        assert exc_info.value.public_code == "provider.configurationInvalid"


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
async def test_output_budget_omits_unknown_cap_and_remains_name_invariant(monkeypatch, api_type):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1", "api_type": api_type},
    )
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [], "status": "completed", "output": []})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    budgets = []
    for name, content, projection in (
        ("arbitrary", "Test", None), ("Qwen/Qwen3.8-27B", "Test", None),
        ("gpt-5.6", "Test", None), ("arbitrary", "x" * 40_000, None),
        ("arbitrary", "Test", 20_000),
    ):
        model = ModelConfig(provider_id=provider.id, model_id=name, supports_streaming=False)
        result = await ProviderService.complete(
            AsyncMock(spec=AsyncSession), provider=provider, model=model,
            messages=[{"role": "system", "content": "Instructions"},
                      {"role": "user", "content": content}],
            tools=[{"name": "read", "parameters": {"type": "object"}}],
            estimated_input_tokens=projection,
        )
        budget = result.provider_data["output_budget"]
        budgets.append(budget)
        field = "max_tokens" if api_type == "chat_completions" else "max_output_tokens"
        assert field not in bodies[-1]
        assert budget["transmittedMaxOutputTokens"] is None
        assert budget["allocatedOutputTokens"] == (
            model.context_window_tokens - 4096 - budget["guardedInputTokens"]
        )
        assert budget["finalEstimatedInputTokens"] == estimate_request_input_tokens(bodies[-1])
    assert budgets[0] == budgets[1] == budgets[2]
    assert budgets[0]["allocatedOutputTokens"] > 16_384
    assert budgets[3]["allocatedOutputTokens"] < budgets[0]["allocatedOutputTokens"]
    assert budgets[4]["guardedInputTokens"] == 22_000


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
@pytest.mark.parametrize(
    ("manual", "provider_cap", "helper", "expected"),
    [(80_000, None, None, 80_000), (80_000, 40_000, None, 40_000),
     (None, 40_000, 7, 7), (3, 40_000, 7, 3)],
)
async def test_output_budget_transports_minimum_cap(
    monkeypatch, api_type, manual, provider_cap, helper, expected,
):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1", "api_type": api_type},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="arbitrary", max_output_tokens=manual,
        discovered_max_output_tokens=provider_cap,
    )
    transport = AsyncMock(return_value=ProviderResult())
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "responses_api", transport)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), provider=provider, model=model,
        messages=[{"role": "user", "content": "Test"}], tools=[], max_output_tokens=helper,
    )
    request = transport.await_args.kwargs["request"]
    body = _responses_body(request) if api_type == "responses" else _chat_body(request)
    field = "max_output_tokens" if api_type == "responses" else "max_tokens"
    budget = result.provider_data["output_budget"]
    assert body[field] == budget["allocatedOutputTokens"] == expected
    assert budget["manualLimit"] == model.max_output_tokens == manual
    assert budget["providerLimit"] == provider_cap
    assert budget["helperLimit"] == helper


@pytest.mark.parametrize(
    "kwargs",
    [{"estimated_input_tokens": -1}, {"estimated_input_tokens": True},
     {"estimated_input_tokens": 1.5}, {"safety_reserve_tokens": -1},
     {"reserved_output_tokens": -1}, {"reserved_output_tokens": True},
     {"max_output_tokens": 0}, {"max_output_tokens": False}],
)
async def test_output_budget_invalid_request_counts_fail_before_transport(monkeypatch, kwargs):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="arbitrary")
    transport = AsyncMock()
    freeze = AsyncMock()
    monkeypatch.setattr(service_module, "chat_completions", transport)
    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), provider=provider, model=model,
            messages=[{"role": "user", "content": "Test"}], tools=[], before_transport=freeze, **kwargs,
        )
    assert exc_info.value.public_code == "provider.configurationInvalid"
    transport.assert_not_awaited()
    freeze.assert_not_awaited()


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
async def test_output_budget_rechecks_pseudonym_expansion_and_required_reserve(monkeypatch, api_type):
    provider = LlmProviderConfig(
        name="Public", adapter_type="openai-compatible",
        config={"base_url": "https://public.test/v1", "api_type": api_type},
    )
    model = ModelConfig(provider_id=provider.id, model_id="arbitrary", context_window_tokens=8192)

    class ExpandingPseudonymizer(service_module.RequestPseudonymizer):
        def protect_messages(self, messages, **kwargs):
            return [{"role": "system", "content": "privacy " * 100},
                    {"role": "user", "content": "placeholder " * 400}]

        def restore_text(self, text, **kwargs):
            return text

    monkeypatch.setattr(service_module, "RequestPseudonymizer", ExpandingPseudonymizer)
    transport = AsyncMock(return_value=ProviderResult())
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "responses_api", transport)
    kwargs = dict(
        provider=provider, model=model, messages=[{"role": "user", "content": "a"}],
        tools=[], estimated_input_tokens=1,
    )
    result = await ProviderService.complete(AsyncMock(spec=AsyncSession), **kwargs)
    budget = result.provider_data["output_budget"]
    assert budget["estimatedInputTokens"] > 1000
    assert budget["allocatedOutputTokens"] < 3000
    transport.reset_mock()
    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), **kwargs, reserved_output_tokens=3000,
        )
    assert exc_info.value.code == "agent.contextWindowExceeded"
    transport.assert_not_awaited()
    with pytest.raises(ProviderError):
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), **{**kwargs, "model": model.model_copy(
                update={"context_window_tokens": 4096}
            )},
        )
    transport.assert_not_awaited()


@pytest.mark.parametrize("serializer", [_chat_body, _responses_body])
def test_output_budget_estimates_framing_tools_and_replayed_continuation(serializer):
    request = ProviderRequest(model="ignored", messages=[{"role": "user", "content": "a"}])
    initial = estimate_request_input_tokens(serializer(request))
    request.max_output_tokens = 99_999
    request.temperature = 0.9
    request.model = "much-longer-model-name" * 100
    assert estimate_request_input_tokens(serializer(request)) == initial
    request.messages.insert(0, {"role": "system", "content": "instructions" * 100})
    request.tools = [{"name": "tool", "description": "description" * 100, "parameters": {}}]
    with_tools = estimate_request_input_tokens(serializer(request))
    assert with_tools > initial + 500
    request.continuation_scope = {"providerId": "same"}
    request.messages.append({
        "role": "assistant", "content": "",
        "provider_data": {
            "continuation_scope": request.continuation_scope,
            "chat_reasoning_details": [{"type": "reasoning.text", "text": "reason" * 1000}],
            "responses_output_items": [{"type": "reasoning", "encrypted_content": "reason" * 1000, "summary": []}],
        },
    })
    assert estimate_request_input_tokens(serializer(request)) > with_tools + 1000


@pytest.mark.parametrize("serializer", [_chat_body, _responses_body])
def test_output_budget_image_and_opaque_payloads_are_not_text(serializer):
    request = ProviderRequest(model="vision", messages=[{"role": "user", "content": "a"}])
    initial = estimate_request_input_tokens(serializer(request))
    request.media = [ProviderMedia(0, "image/png", data_url="data:image/png;base64,a", status="ready")]
    small = estimate_request_input_tokens(serializer(request))
    request.media[0].data_url += "a" * 1_000_000
    assert estimate_request_input_tokens(serializer(request)) == small
    assert initial + 2048 < small < initial + 2200
    request.messages.append({
        "role": "assistant", "content": "", "provider_data": {
            "continuation_scope": {"providerId": "same"},
            "responses_output_items": [{"type": "reasoning", "encrypted_content": "a" * 1_000_000}],
            "chat_reasoning_details": [{"type": "reasoning.encrypted", "data": "a" * 1_000_000}],
        },
    })
    request.continuation_scope = {"providerId": "same"}
    reserve = 187_594 if serializer is _responses_body else 8_192
    assert small + reserve < estimate_request_input_tokens(serializer(request)) < small + reserve + 200


@pytest.mark.parametrize("modality", ["audio", "video"])
@pytest.mark.parametrize("helper", [None, 7, 16_384])
@pytest.mark.parametrize("manual", [None, 8_192])
async def test_output_budget_large_native_media_has_only_explicit_caps(
    monkeypatch, modality, helper, manual,
):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="media", input_modalities={"text", modality},
        max_output_tokens=manual,
    )
    transport = AsyncMock(return_value=ProviderResult())
    monkeypatch.setattr(service_module, "chat_completions", transport)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), provider=provider, model=model,
        messages=[{"role": "user", "content": "Inspect"}], tools=[], max_output_tokens=helper,
        media_inputs=[ProviderMediaInput(
            0, b"a" * (17 * 1024 * 1024),
            "audio/wav" if modality == "audio" else "video/mp4", modality,
        )],
    )
    budget = result.provider_data["output_budget"]
    assert 8192 < budget["estimatedInputTokens"] < 8400
    assert budget["mediaInputTokensUnknown"] is True
    capacity = model.context_window_tokens - 4096 - budget["guardedInputTokens"]
    assert budget["allocatedOutputTokens"] == min(
        value for value in (capacity, manual, helper) if value is not None
    )
    assert budget["helperLimit"] == helper
    if helper is None:
        assert budget["allocatedOutputTokens"] > 2048
        assert budget["mode"] == ("auto" if manual is None else "manual")
    assert transport.await_args.kwargs["request"].max_output_tokens == (
        budget["allocatedOutputTokens"]
        if manual is not None or helper is not None
        else None
    )


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("usage,known", [
    ({"reasoning_tokens": 0, "output_tokens": 100}, True),
    ({"reasoning_tokens": 32, "output_tokens": 100}, True),
    ({"reasoning_tokens": 20_000, "output_tokens": 21_000}, True),
    (None, False), ({}, False),
    ({"reasoning_tokens": -1, "output_tokens": 100}, False),
    ({"reasoning_tokens": True, "output_tokens": 100}, False),
    ({"reasoning_tokens": "32", "output_tokens": 100}, False),
    ({"reasoning_tokens": 32.0, "output_tokens": 100}, False),
    ({"reasoning_tokens": 32}, False),
    ({"reasoning_tokens": 101, "output_tokens": 100}, False),
])
def test_responses_opaque_usage_is_local_and_charged_per_source_response(count, usage, known):
    scope = {"providerId": "same"}
    data = {"continuation_scope": scope, "usage": usage, "responses_output_items": [
        {"type": "reasoning", "encrypted_content": "a" * size} for size in (1200, 1600)[:count]
    ]}
    request = ProviderRequest(
        model="test", continuation_scope=scope,
        messages=[{"role": "system", "content": "Host"}, {"role": "user", "content": "Inspect"}, {
            "role": "assistant", "content": "", "provider_data": data,
            "tool_calls": [{"id": "call", "name": "browser", "arguments": {"action": "tabs"}}],
        }],
        media=[ProviderMedia(1, "image/png", data_url="data:image/png;base64,a", status="ready")],
    )
    original = deepcopy(request)
    estimates = {}
    body = _responses_body(request, reasoning_token_estimates=estimates)
    assert body == _responses_body(request)
    assert request == original
    if known:
        reserve = (usage["reasoning_tokens"] + 256 + count - 1) // count
        assert list(estimates.values()) == [reserve] * count
        assert all(body["input"][index]["type"] == "reasoning" for index in estimates)
    else:
        assert estimates == {}
    without_payload = {**body, "input": [
        {key: value for key, value in item.items() if key != "encrypted_content"} for item in body["input"]
    ]}
    fallback = 319 if count == 1 else 319 + 394
    assert estimate_request_input_tokens(body, reasoning_token_estimates=estimates) == (
        estimate_request_input_tokens(without_payload) + (sum(estimates.values()) if known else fallback)
    )
    request.continuation_scope = {"providerId": "different"}
    body = _responses_body(request, reasoning_token_estimates=estimates)
    assert estimates == {}
    assert not any(item.get("encrypted_content") for item in body["input"])


async def test_long_responses_tool_chain_uses_same_estimate_before_transport(monkeypatch):
    provider = LlmProviderConfig(
        name="Cloud", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://cloud.test/v1", "api_type": "responses"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="test", context_window_tokens=272_000)
    messages = [{"role": "user", "content": "Test the browser"}]
    first = await ProviderService.prepare_request(provider=provider, model=model, messages=messages, tools=[])
    for index in range(40):
        messages.extend([{
            "role": "assistant", "content": "",
            "tool_calls": [{"id": str(index), "name": "browser", "arguments": {"action": "tabs"}}],
            "provider_data": {
                "continuation_scope": first.request.continuation_scope,
                "usage": {"reasoning_tokens": 12, "output_tokens": 80},
                "responses_output_items": [{"type": "reasoning", "encrypted_content": f"opaque-{index}"}],
            },
        }, {"role": "tool", "tool_call_id": str(index), "content": "{\"tabs\":[]}"}])
    original = deepcopy(messages)
    prepared = await ProviderService.prepare_request(provider=provider, model=model, messages=messages, tools=[])
    body = _responses_body(prepared.request)
    assert prepared.estimated_input_tokens < 20_000
    session = ChatSession(id=uuid4())
    records = [Message(id=uuid4(), session_id=session.id, **deepcopy(message)) for message in messages]
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    summarize = AsyncMock()

    async def estimate(projected):
        return (await ProviderService.prepare_request(
            provider=provider, model=model, messages=projected, tools=[],
        )).estimated_input_tokens

    projection = await ContextManager.build(
        db, chat_session=session, history=await ContextManager.history(db, session.id, records),
        system_prompt="Use the browser",
        model=model, settings=AgentRuntimeSettings(), summarize=summarize, estimate_request=estimate,
    )
    summarize.assert_not_awaited()
    db.commit.assert_not_awaited()
    projected = await ProviderService.prepare_request(
        provider=provider, model=model, messages=projection.messages, tools=[],
    )
    assert projection.estimated_input_tokens == projected.estimated_input_tokens
    transport = AsyncMock(return_value=ProviderResult())
    monkeypatch.setattr(service_module, "responses_api", transport)
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), provider=provider, model=model, messages=messages, tools=[],
        estimated_input_tokens=prepared.estimated_input_tokens,
    )
    budget = result.provider_data["output_budget"]
    assert budget["finalEstimatedInputTokens"] == prepared.estimated_input_tokens
    sent = _responses_body(transport.await_args.kwargs["request"])
    assert sent["input"] == body["input"]
    assert len([item for item in sent["input"] if item.get("encrypted_content")]) == 40
    assert messages == original
    # Reported reasoning above the old fixed reserve still consumes real capacity.
    messages[-2]["provider_data"]["usage"] = {"reasoning_tokens": 300_000, "output_tokens": 300_100}
    transport.reset_mock()
    with pytest.raises(ProviderError) as error:
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), provider=provider, model=model, messages=messages, tools=[],
        )
    assert error.value.code == "agent.contextWindowExceeded"
    transport.assert_not_awaited()


@pytest.mark.parametrize("api_type", ["chat_completions", "responses"])
@pytest.mark.parametrize(("manual", "helper"), [(None, 128), (128, None)])
async def test_complete_loads_configured_safety_for_small_context_helpers(
    monkeypatch, api_type, manual, helper,
):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1", "api_type": api_type},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="small", context_window_tokens=512,
        max_output_tokens=manual,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = SimpleNamespace(data={"safety_reserve_tokens": 0})
    transport = AsyncMock(return_value=ProviderResult(content="Short title"))
    monkeypatch.setattr(service_module, "chat_completions", transport)
    monkeypatch.setattr(service_module, "responses_api", transport)
    kwargs = dict(
        provider=provider, model=model, messages=[{"role": "user", "content": "Name this chat"}],
        tools=[], max_output_tokens=helper,
    )
    result = await ProviderService.complete(db, **kwargs)
    db.scalar.assert_awaited_once()
    statement = db.scalar.await_args.args[0]
    assert "agent-runtime" in statement.compile().params.values()
    assert "settings.user_id IS NULL" in str(statement)
    assert result.provider_data["output_budget"]["safetyReserveTokens"] == 0
    assert transport.await_args.kwargs["request"].max_output_tokens == 128

    db.scalar.return_value = SimpleNamespace(data={"safety_reserve_tokens": 512})
    transport.reset_mock()
    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(db, **kwargs)
    assert exc_info.value.code == "agent.contextWindowExceeded"
    assert db.scalar.await_count == 2
    transport.assert_not_awaited()


@pytest.mark.parametrize("safety", [0, 4096])
async def test_complete_explicit_safety_snapshot_skips_settings_lookup(monkeypatch, safety):
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="model")
    load = AsyncMock(side_effect=AssertionError("Explicit safety must not load settings"))
    monkeypatch.setattr(service_module.SettingsStore, "load", load)
    monkeypatch.setattr(service_module, "chat_completions", AsyncMock(return_value=ProviderResult()))
    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), provider=provider, model=model,
        messages=[{"role": "user", "content": "Test"}], tools=[], safety_reserve_tokens=safety,
    )
    load.assert_not_awaited()
    budget = result.provider_data["output_budget"]
    assert budget["safetyReserveTokens"] == safety
    assert budget["allocatedOutputTokens"] == (
        model.context_window_tokens - safety - budget["guardedInputTokens"]
    )


@pytest.mark.parametrize(
    ("adapter_type", "api_type"),
    [("openai-compatible", "chat_completions"), ("openai-compatible", "responses"),
     ("openai-codex", "responses"), ("lemonade", "chat_completions")],
)
async def test_prepare_is_local_and_matches_transmitted_request(monkeypatch, adapter_type, api_type):
    provider = LlmProviderConfig(
        name="Test", adapter_type=adapter_type, credential_id=uuid4(),
        pseudonymization_enabled=False,
        config={"base_url": "https://local.test/v1", "api_type": api_type},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id="openai-codex/test" if adapter_type == "openai-codex" else "test",
        supports_streaming=False, supports_image_input=True,
        discovery_metadata={"recipe": "llamacpp", "owned_by": "llamacpp"},
    )
    tools = [{"name": "inspect", "parameters": {
        "type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 200},
    }}]
    messages = [{"role": "system", "content": "Instructions"},
                {"role": "user", "content": "Inspect"},
                {"role": "assistant", "content": "Checked", "tool_calls": [
                    {"id": "call", "name": "inspect", "arguments": {"text": '\\"\n' * 100}},
                ]},
                {"role": "tool", "tool_call_id": "call", "content": "Result"}]
    original = deepcopy((messages, tools))
    load = AsyncMock(return_value=SimpleNamespace())
    decrypt = Mock(return_value={"api_key": "dummy"})
    refresh = AsyncMock(return_value={"access": "dummy", "account_id": "test"})
    settings = AsyncMock(side_effect=AssertionError("Preparation must not load settings"))
    adapter = service_module.PROVIDER_ADAPTERS[adapter_type]
    operation = AsyncMock(wraps=adapter.operation)
    monkeypatch.setattr(service_module, "PROVIDER_ADAPTERS", {
        **service_module.PROVIDER_ADAPTERS, adapter_type: replace(adapter, operation=operation),
    })
    monkeypatch.setattr(service_module, "load_credential", load)
    monkeypatch.setattr(service_module, "read_credential", decrypt)
    monkeypatch.setattr(service_module, "refresh_codex_credential", refresh)
    monkeypatch.setattr(service_module.SettingsStore, "load", settings)
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        assert request.headers.get("session-id") == ("test-session" if adapter.codex_auth else None)
        return httpx.Response(200, json={"choices": [], "status": "completed", "output": []})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "mato_loop_backend.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    options = dict(
        provider=provider, model=model, messages=messages, tools=tools,
        tool_choice="required", prompt_cache_key="test-session",
        target_trust_level=TrustLevel.PRIVATE, reasoning_effort=ReasoningEffort.NONE,
        media_inputs=[ProviderMediaInput(
            message_index=1, data=_png_bytes(), mime_type="image/png",
        )],
    )
    prepared = await ProviderService.prepare_request(**options)
    assert prepared.api_type == api_type
    assert prepared.request.continuation_scope["trustLevel"] == "private"
    assert "Instructions" not in repr(prepared)
    assert prepared.request.max_output_tokens is None
    load.assert_not_awaited()
    decrypt.assert_not_called()
    refresh.assert_not_awaited()
    settings.assert_not_awaited()
    operation.assert_not_awaited()
    assert bodies == []

    with pytest.raises(ProviderError, match="Insufficient context"):
        await ProviderService.complete(
            AsyncMock(spec=AsyncSession), **options,
            safety_reserve_tokens=model.context_window_tokens,
        )
    load.assert_not_awaited()
    decrypt.assert_not_called()
    refresh.assert_not_awaited()
    operation.assert_not_awaited()
    assert bodies == []

    result = await ProviderService.complete(
        AsyncMock(spec=AsyncSession), **options, safety_reserve_tokens=0,
        estimated_input_tokens=prepared.estimated_input_tokens,
    )
    assert len(bodies) == 1
    assert prepared.estimated_input_tokens == estimate_request_input_tokens(
        bodies[0], model.characters_per_token,
    ) == result.provider_data["output_budget"]["finalEstimatedInputTokens"]
    load.assert_awaited_once()
    operation.assert_awaited_once()
    assert refresh.await_count == int(adapter.codex_auth)
    assert decrypt.call_count == int(not adapter.codex_auth)
    settings.assert_not_awaited()
    assert (messages, tools) == original

    # A key replaced after preparation must not result in an anonymous retry.
    load.return_value = None
    with pytest.raises(ProviderError) as error:
        await ProviderService.complete(AsyncMock(spec=AsyncSession), prepared_request=prepared, safety_reserve_tokens=0)
    assert error.value.code == "provider.notConnected"
    operation.assert_awaited_once()


@pytest.mark.parametrize("route", ["/chat/completions", "/responses"])
async def test_github_copilot_discovery_and_tool_round(monkeypatch, route, caplog):
    from mato_loop_backend.api.routes.providers import _model_reasoning_options

    token = "github_pat_test"
    session_key = str(uuid4())
    catalog = {
        "id": "gpt-example", "model_picker_enabled": True,
        "supported_endpoints": [route, "ws:/responses"],
        "capabilities": {
            "supports": {"tool_calls": True, "reasoning_effort": ["medium", "high", "unknown"]},
            "limits": {
                "max_context_window_tokens": 32_000,
                "max_prompt_tokens": 16_000,
                "max_output_tokens": 4_000,
            },
        },
    }
    calls = []
    provider_error = False
    model_headers = {"X-Interaction-Id", "X-Interaction-Type", "X-Initiator", "Openai-Intent", "X-GitHub-Api-Version"}

    def wire(request):
        assert request.headers["Authorization"] == f"Bearer {token}"
        assert request.headers["Copilot-Integration-Id"] == "copilot-developer-cli"
        if request.method == "GET":
            assert not any(name in request.headers for name in model_headers)
            assert request.headers.get("User-Agent") != f"MatoLoop/{__version__}"
        if str(request.url) == github_copilot.ACCOUNT_URL:
            return httpx.Response(200, json={"endpoints": {"api": github_copilot.DEFAULT_API_URL}})
        assert request.url.host == "api.individual.githubcopilot.com"
        if request.url.path == "/models":
            return httpx.Response(200, json={"data": [catalog, {
                **catalog, "id": "claude-example", "supported_endpoints": ["/v1/messages"],
            }]})
        assert request.url.path == route
        assert request.headers["Openai-Intent"] == "conversation-edits"
        assert request.headers["X-GitHub-Api-Version"] == "2026-08-01"
        assert request.headers["User-Agent"] == f"MatoLoop/{__version__}"
        body = json.loads(request.content)
        assert body["model"] == "gpt-example"
        assert body["max_output_tokens" if route == "/responses" else "max_tokens"] == 4_000
        assert request.headers.get("X-Interaction-Id") == (None if provider_error else session_key)
        if provider_error:
            assert "prompt_cache_key" not in body
            return httpx.Response(400, json={"error": {
                "code": "context_length_exceeded", "message": "private upstream details",
            }})
        assert body["prompt_cache_key"] == session_key
        calls.append((request.headers["X-Interaction-Type"], request.headers["X-Initiator"], body))
        billing = {"copilot_usage": {"total_nano_aiu": 125_000_001 if route == "/responses" else 0}}
        if route == "/responses":
            item = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                    "name": "lookup", "arguments": '{"key":"value"}'}
            reasoning = {"type": "reasoning", "id": "rs_1", "encrypted_content": "opaque", "summary": []}
            events = [{"type": "response.output_item.done", "item": item}, {
                "type": "response.completed", "response": {"status": "completed", "output": [reasoning, item]},
                **billing,
            }]
        else:
            events = [{"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": "call_1", "function": {"name": "lookup", "arguments": '{"key":"value"}'},
            }]}, "finish_reason": "tool_calls"}]}, billing]
        return httpx.Response(200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events))

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: client(
        *a, transport=httpx.MockTransport(wire), **kw,
    ))
    monkeypatch.setattr(service_module, "load_credential", AsyncMock(return_value=object()))
    monkeypatch.setattr(service_module, "read_credential", Mock(return_value={"api_key": token}))
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    provider = LlmProviderConfig(name="Copilot", adapter_type="github-copilot", credential_id=uuid4(),
        pseudonymization_enabled=False,
    )
    db = AsyncMock(spec=AsyncSession)
    settings = AiSettings(providers=[provider])
    ProviderSettingsService._reconcile_discovered_models(
        settings, provider, await ProviderService.discover_models(db, provider=provider),
    )
    model, = settings.models
    assert (model.context_window_tokens, model.discovered_max_prompt_tokens) == (32_000, 16_000)
    assert model.discovery_metadata["copilot_websocket"] is (route == "/responses")
    messages = [{"role": "user", "content": "Look up a value"}]
    tools = [{"name": "lookup", "parameters": {"type": "object"}}]
    user_id = uuid4()

    async def complete(purpose="chat", parent_session_id=None, reasoning_effort=None):
        options = dict(provider=provider, model=model, messages=messages, tools=tools, prompt_cache_key=session_key,
                       reasoning_effort=reasoning_effort)
        prepared = await ProviderService.prepare_request(**options, chat=purpose == "chat")
        usage = UsageContext(user_id, purpose, parent_session_id=parent_session_id)
        if purpose != "chat":
            return await ProviderService.complete(db, prepared_request=prepared, usage_context=usage)
        return await ProviderService.complete_chat(db, **await _chat_dispatch(db, prepared, usage))

    result = await complete()
    assert (result.reported_usage.unit, result.reported_usage.nano_units) == (
        "github_ai_credit", 125_000_001 if route == "/responses" else 0,
    )
    assert result.provider_data["output_budget"]["allocatedOutputTokens"] == 4_000
    assert result.provider_data["output_budget"]["transmittedMaxOutputTokens"] == 4_000
    call, = result.tool_calls
    assert (call.id, call.name, call.arguments) == ("call_1", "lookup", {"key": "value"})
    messages.extend([
        {"role": "assistant", "content": "", "provider_data": result.provider_data, "tool_calls": [{
            "id": call.id, "name": call.name, "arguments": call.arguments,
        }]},
        {"role": "tool", "tool_call_id": call.id, "content": "Found"},
    ])
    await complete(reasoning_effort=ReasoningEffort.HIGH if route == "/responses" else None)
    (first_type, first_initiator, first_body), (second_type, second_initiator, second_body) = calls
    assert (first_type, first_initiator, second_type, second_initiator) == (
        "conversation-agent", "user", "conversation-agent", "agent",
    )
    key = "input" if route == "/responses" else "messages"
    assert second_body[key][:len(first_body[key])] == first_body[key]
    assert "Found" in str(second_body[key][-1])
    assert (_model_reasoning_options(provider, model), first_body.get("reasoning"), second_body.get("reasoning")) == (
        (["medium", "high"], None, {"effort": "high"}) if route == "/responses" else ([], None, None)
    )
    if route == "/responses":
        assert [item["encrypted_content"] for item in second_body[key] if item.get("type") == "reasoning"] == ["opaque"]

    messages.append({"role": "user", "content": "Host state", HOST_RUNTIME_CONTEXT: True})
    await complete()
    messages.pop()
    messages.append({"role": "user", "content": "And now?"})
    await complete()
    messages[:] = [{"role": "user", "content": "Continue."}]
    await complete(parent_session_id=uuid4())
    await complete("compaction")
    await complete("title")
    assert [call[:2] for call in calls[2:]] == [
        ("conversation-agent", "agent"), ("conversation-agent", "user"),
        ("conversation-subagent", "agent"), ("conversation-compaction", "agent"), ("conversation-background", "agent"),
    ]

    provider_error = True
    with pytest.raises(ProviderError) as exc_info:
        await ProviderService.complete(db, provider=provider, model=model, messages=messages, tools=tools)
    assert exc_info.value.public_code == "agent.contextWindowExceeded"
    assert "private upstream details" not in caplog.text + str(exc_info.value)


@pytest.mark.usefixtures("skip_provider_backoff")
@pytest.mark.parametrize("adapter", ["github-copilot", "openai-codex"])
@pytest.mark.parametrize("protected", [False, True])
async def test_responses_final_phase_survives_user_followup(monkeypatch, adapter, protected):
    from mato_loop_backend.providers import responses_socket

    provider = LlmProviderConfig(name="Test", adapter_type=adapter, credential_id=uuid4(),
                                 pseudonymization_enabled=protected)
    model = ModelConfig(provider_id=provider.id, model_id="gpt-example", discovery_metadata={
        "copilot_api_type": "responses", "copilot_websocket": True,
    })
    monkeypatch.setattr(service_module, "load_credential", AsyncMock(return_value=object()))
    monkeypatch.setattr(service_module, "read_credential", Mock(return_value={"api_key": uuid4().hex}))
    monkeypatch.setattr(service_module, "refresh_codex_credential", AsyncMock(return_value={"access": "fixture"}))
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    monkeypatch.setattr(github_copilot, "account_api_url", AsyncMock(return_value="https://example.invalid"))
    answer = {"type": "message", "role": "assistant", "phase": "final_answer",
              "content": [{"type": "output_text", "text": "OK"}]}

    async def events(**kwargs):
        yield {"type": "response.output_text.delta", "delta": "OK"}
        yield {"type": "response.output_item.done", "item": answer}
        yield {"type": "response.completed", "response": {"id": "r1"}}

    monkeypatch.setattr(responses_socket, "events", events)
    session_id = uuid4()
    messages = [{"role": "user", "content": "Start"}]
    options = dict(provider=provider, model=model, tools=[], messages=messages, prompt_cache_key=str(session_id),
                   pseudonymization_key=b"p" * 32,
                   replay_binding=ProviderService.context_destination(provider, TrustLevel.PUBLIC, protected))
    prepared = await ProviderService.prepare_request(**options, chat=True)
    db = AsyncMock(spec=AsyncSession)
    result = await ProviderService.complete_chat(
        db, turn_state=ProviderTurnState(),
        **await _chat_dispatch(db, prepared, UsageContext(uuid4(), "chat", session_id=session_id)),
    )
    messages.extend([{"role": "assistant", "content": result.content,
                      "provider_data": json.loads(json.dumps(result.provider_data))},
                     {"role": "user", "content": "Next"}])
    replay = await ProviderService.prepare_request(**options)
    assert _responses_body(replay.request)["input"][-2] == openai_compatible._responses_replay_items([answer])[0]
    renamed = model.model_copy(update={"model_id": "other-wire-model"})
    changed = await ProviderService.prepare_request(**(options | {"model": renamed}))
    assert _responses_body(changed.request)["input"][-2] == {"role": "assistant", "content": answer["content"]}
    provider.credential_id = uuid4()
    changed = await ProviderService.prepare_request(**options)
    assert "phase" not in _responses_body(changed.request)["input"][-2]
    if adapter == "openai-codex":
        messages[-2]["provider_data"] = {"codex_final_answer": True}
        legacy = await ProviderService.prepare_request(**options)
        assert _responses_body(legacy.request)["input"][-2] == {"role": "assistant", "content": answer["content"]}


@pytest.mark.usefixtures("skip_provider_backoff")
async def test_github_copilot_reuses_socket_and_falls_back_with_full_input(monkeypatch, unused_tcp_port):
    from aiohttp import web

    from mato_loop_backend.providers import responses_socket

    session_id = uuid4()
    usage = UsageContext(uuid4(), "chat", session_id=session_id)
    provider = LlmProviderConfig(name="Copilot", adapter_type="github-copilot", credential_id=uuid4(),
                                 pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="gpt-example", discovery_metadata={
        "copilot_api_type": "responses", "copilot_websocket": True,
    })
    db = AsyncMock(spec=AsyncSession)
    endpoint = f"http://localhost:{unused_tcp_port}"
    stale = f"{endpoint}/stale"
    monkeypatch.setattr(github_copilot, "account_api_url", AsyncMock(side_effect=[stale, endpoint, endpoint, endpoint]))
    forget = Mock()
    monkeypatch.setattr(github_copilot, "forget_api_url", forget)
    monkeypatch.setattr(service_module, "load_credential", AsyncMock(return_value=object()))
    monkeypatch.setattr(service_module, "read_credential", Mock(return_value={"api_key": "fixture"}))
    monkeypatch.setattr(service_module, "start_attempt", AsyncMock(return_value=None))
    item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "lookup", "arguments": '{"z":"Ö","a":2}'}
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "stream-fixture"}
    requests, frames, timeline = [], [], []

    async def serve(request):
        requests.append((request.method, request.headers.get("X-Initiator"), request.headers.get("OpenAI-Beta")))
        if request.method == "POST":
            frames.append(await request.json())
            return web.Response(text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n',
                                content_type="text/event-stream")
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            frames.append(json.loads(message.data))
            if len(frames) == 1:
                await socket.send_json({"type": "response.output_item.done", "item": reasoning})
                await socket.send_json({"type": "response.output_item.done", "item": item})
                await socket.send_json({"type": "response.completed", "response": {
                    "id": "r1", "output": [{**reasoning, "encrypted_content": "terminal-fixture"}, item],
                }})
            else:
                await socket.send_json({"type": "error", "error": {"code": "previous_response_not_found"}})
        return socket

    messages = [{"role": "user", "content": "Look up a value"}]

    async def complete():
        options = dict(
            provider=provider, model=model, messages=messages,
            tools=[{"name": "lookup", "parameters": {"type": "object"}}],
            prompt_cache_key=str(session_id),
        )
        prepared = await ProviderService.prepare_request(**options, chat=True)
        return await ProviderService.complete_chat(
            db, **await _chat_dispatch(db, prepared, usage),
            on_transport_event=lambda event, data: timeline.append((event, data)),
        )

    async def unauthorized(_request):
        return web.Response(status=401)

    app = web.Application()
    app.router.add_get("/stale/responses", unauthorized)
    app.router.add_route("*", "/responses", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "localhost", unused_tcp_port).start()
        result = await complete()
        messages.extend([
            {"role": "assistant", "content": "", "provider_data": result.provider_data, "tool_calls": [
                {"id": "call_1", "name": "lookup", "arguments": {"a": 2, "z": "Ö"}},
            ]},
            {"role": "tool", "tool_call_id": "call_1", "content": "Found"},
        ])
        await complete()
        provider.websocket_enabled = False
        await complete()
    finally:
        await responses_socket.close_idle()
        await runner.cleanup()

    forget.assert_called_once()
    assert forget.call_args.args[1] == stale
    assert requests == [("GET", None, None), ("POST", "agent", None), ("POST", "agent", None)]
    first, delta, fallback, http_only = frames
    assert http_only == fallback
    output = {"type": "function_call_output", "call_id": "call_1", "output": "Found"}
    assert (first["initiator"], delta["initiator"], delta["previous_response_id"], delta["input"]) == (
        "user", "agent", "r1", [output],
    )
    assert "previous_response_id" not in fallback and fallback["input"][-1] == output
    assert fallback["input"][-3] == reasoning
    assert fallback["input"][-2]["arguments"] == json.dumps({"a": 2, "z": "Ö"})
    assert fallback["input"][:len(first["input"])] == first["input"]
    assert [
        (event, data["transport"], data["inputMode"], data["reused"],
         data.get("providerErrorCode"), data.get("retryDecision"), data.get("fallbackTransport"))
        for event, data in timeline
    ] == [
        ("model.transportCompleted", "websocket", "full", False, None, None, None),
        ("model.transportFailed", "websocket", "delta", True, "previous_response_not_found", "fallback", "http"),
        ("model.transportRecovered", "http", "full", False, None, None, None),
        ("model.transportCompleted", "http", "full", False, None, None, None),
    ]


async def test_github_copilot_rejects_untrusted_catalog_origin():
    requests = []

    def wire(request):
        requests.append(str(request.url))
        return httpx.Response(200, json={"endpoints": {"api": "https://api.individual.githubcopilot.com.example.org"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as client:
        with pytest.raises(ProviderError, match="Untrusted"):
            await github_copilot.resolve_api_url(client, "github_pat_test")
    assert requests == [github_copilot.ACCOUNT_URL]


def test_github_copilot_prefers_responses_for_mai_code() -> None:
    model = github_copilot._model({
        "id": "mai-code-2",
        "model_picker_enabled": True,
        "supported_endpoints": ["/chat/completions", "/responses"],
        "capabilities": {"supports": {"tool_calls": True}},
    })

    assert model is not None
    assert model.metadata["copilot_api_type"] == "responses"

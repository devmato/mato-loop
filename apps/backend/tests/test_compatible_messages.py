import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import providers as routes
from mato_loop_backend.providers import anthropic, service
from mato_loop_backend.providers.adapters import native_modalities, quota_fetcher
from mato_loop_backend.providers.base import ProviderError, ProviderMediaInput
from mato_loop_backend.providers.minimax.models import OPENAI_BASE_URL
from mato_loop_backend.providers.minimax.quota import fetch_minimax_quota
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings import AiSettings
from mato_loop_backend.settings.models import LlmProviderConfig, ModelConfig

MINIMAX = "https://api.minimax.io/anthropic/v1"
CUSTOM = "https://api.minimax.io.example.test/anthropic/v1"
FAKE = "fake-key"


def _provider(url):
    return LlmProviderConfig(
        name="MiniMax", adapter_type="openai-compatible", pseudonymization_enabled=False,
        config={"base_url": url, "api_type": "messages"},
    )


async def test_custom_messages_discovery_and_dispatch_are_not_claude_or_minimax(monkeypatch):
    provider = _provider(CUSTOM)
    provider.credential_id = uuid4()
    db = AsyncMock()
    db.get.return_value = SimpleNamespace(user_id=None, kind="openai-compatible-api-key")
    monkeypatch.setattr(service, "read_credential", lambda _: {"api_key": FAKE})

    def send(request):
        assert request.headers["x-api-key"] == FAKE and "authorization" not in request.headers
        if request.method == "GET":
            assert str(request.url) == f"{CUSTOM}/models"
            return httpx.Response(200, json={"data": [{"id": "claude-opus-5-5", "max_tokens": 64000}]})
        assert str(request.url) == f"{CUSTOM}/messages"
        body = json.loads(request.content)
        assert body["max_tokens"] > anthropic.DEFAULT_MAX_TOKENS
        assert "cache_control" not in str(body) and "thinking" not in body
        assert body["messages"][-1]["role"] == "user"
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(send)))
    discovered, = await ProviderService.discover_models(db, provider=provider)
    assert discovered.metadata["anthropic_max_output_tokens"] == 64000
    assert quota_fetcher(provider) is None
    model = ModelConfig(provider_id=provider.id, model_id=discovered.id, supports_streaming=False)
    prepared = await ProviderService.prepare_request(
        provider=provider, model=model, tools=[],
        messages=[{"role": "user", "content": "Hi"}, {"role": "system", "content": "Update"}],
    )
    assert await ProviderService.count_input_tokens(db, provider=provider, prepared=prepared) is None
    await ProviderService.complete(db, prepared_request=prepared, safety_reserve_tokens=0)
    db.get.return_value.kind = "anthropic-api-key"
    with pytest.raises(ProviderError) as error:
        await ProviderService.discover_models(db, provider=provider)
    assert error.value.public_code == "provider.notConnected"


async def test_minimax_messages_tool_round_replays_unsigned_thinking_only_on_same_route(monkeypatch):
    provider = _provider(MINIMAX)
    model = ModelConfig(
        provider_id=provider.id, model_id="MiniMax-M4", supports_streaming=False, supports_parallel_tool_calls=False,
        input_modalities=["text", "image", "video", "pdf", "audio"], discovered_max_output_tokens=8192,
    )
    assert quota_fetcher(provider) is fetch_minimax_quota
    assert native_modalities(provider, model) == {"image", "video"}
    blocks = [{"type": "thinking", "thinking": "Plan", "extra": "retained"},
              {"type": "tool_use", "name": "probe", "id": "a", "input": {}}]

    def send(request):
        assert str(request.url) == f"{MINIMAX}/messages"
        assert request.headers["authorization"] == f"Bearer {FAKE}"
        body = json.loads(request.content)
        assert body["tool_choice"] == {"type": "auto"}
        assert body["output_config"] == {"effort": "xhigh"} and body["thinking"] == {"type": "adaptive"}
        assert body["max_tokens"] == 8192
        assert body["messages"][0]["content"][-1] == {
            "type": "video", "source": {"type": "base64", "media_type": "video/mp4", "data": "YWJj"},
        }
        return httpx.Response(200, json={"stop_reason": "tool_use", "content": blocks})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(send)))
    prepared = await ProviderService.prepare_request(
        provider=provider, model=model, reasoning_effort="xhigh", tool_choice="required",
        tools=[{"name": "probe", "parameters": {"type": "object"}}], messages=[{"role": "user", "content": "Probe"}],
        media_inputs=[ProviderMediaInput(0, b"abc", "video/mp4", "video")],
    )
    result = await ProviderService.complete(None, prepared_request=prepared, eval_api_key=FAKE, safety_reserve_tokens=0)
    followup = prepared.request
    followup.messages.extend([
        {"role": "assistant", "content": "", "provider_data": result.provider_data,
         "tool_calls": [{"id": "a", "name": "probe", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "a", "content": "ok"},
    ])
    assert anthropic.messages_body(followup)["messages"][1]["content"] == blocks
    followup.continuation_scope["endpoint"] = CUSTOM
    assert anthropic.messages_body(followup)["messages"][1]["content"] == blocks[1:]


async def test_provider_key_can_switch_minimax_protocol_but_not_destination(monkeypatch):
    provider = _provider(MINIMAX)
    provider.credential_id = original = uuid4()
    settings = AiSettings(providers=[provider])
    monkeypatch.setattr(routes.ProviderSettingsService, "save", AsyncMock())
    monkeypatch.setattr(routes, "_settings_response", AsyncMock())

    async def change(url, api):
        payload = routes.OpenAIProviderRequest(name=provider.name, base_url=url, api_type=api)
        await routes._save_openai_provider(None, settings, payload, provider)

    await change(OPENAI_BASE_URL, "chat_completions")
    await change(MINIMAX, "messages")
    assert provider.credential_id == original
    with pytest.raises(ApiError) as error:
        await change(CUSTOM, "messages")
    assert error.value.code == "provider.configurationInvalid"

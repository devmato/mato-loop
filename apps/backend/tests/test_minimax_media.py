import base64
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from mato_loop_backend.media.attachments import _safe_metadata
from mato_loop_backend.providers import media
from mato_loop_backend.providers.minimax.models import OPENAI_BASE_URL
from mato_loop_backend.providers.minimax.quota import _windows
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.providers.settings_service import ProviderSettingsService
from mato_loop_backend.settings import AiSettings, ModelCapability
from mato_loop_backend.settings.models import LlmProviderConfig
from mato_loop_backend.tools.media import _qr_code_png


def _catalog():
    provider = LlmProviderConfig(
        name="MiniMax", adapter_type="openai-compatible", credential_id=uuid4(),
        config={"base_url": "https://api.minimax.io/anthropic/v1", "api_type": "messages"},
    )
    settings = AiSettings(providers=[provider])
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [DiscoveredModel(id="MiniMax-M4")])
    return settings, provider


def test_minimax_video_is_opt_in_and_bound_to_the_official_endpoint():
    settings, provider = _catalog()
    h3 = next(m for m in settings.models if m.model_id == "MiniMax-H3")
    settings.video_generation_model_id = h3.id
    assert not media.available_media_capabilities(settings)
    h3.enabled = True
    provider.config = {"base_url": OPENAI_BASE_URL, "api_type": "responses"}
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [DiscoveredModel(id="MiniMax-M4")])
    assert media.available_media_capabilities(settings) == {ModelCapability.VIDEO_GENERATION}
    provider.config["base_url"] = "https://api.minimax.io.example.org/v1"
    assert not media.available_media_capabilities(settings)


@pytest.mark.parametrize("editing", [False, True])
async def test_minimax_images_use_images_api_even_for_messages(monkeypatch, editing):
    settings, provider = _catalog()
    model = next(m for m in settings.models if m.model_id == "MiniMax-H3-Image")
    model.enabled = True
    provider.credential_id = None
    resolved = await media.MediaService._resolve_target(None, model, provider)
    png = _qr_code_png("test")

    def handle(request):
        endpoint = "edits" if editing else "generations"
        assert str(request.url) == f"{OPENAI_BASE_URL}/images/{endpoint}"
        assert request.extensions["timeout"]["read"] == 600
        if not editing:
            assert json.loads(request.content)["response_format"] == "b64_json"
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png).decode()}], "usage": {
            "total_tokens": 46, "generated_images": 1, "extra": "untrusted",
        }})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw, transport=httpx.MockTransport(handle)))
    monkeypatch.setattr(media.MediaService, "resolve_model", AsyncMock(return_value=resolved))
    kwargs = {"db": None, "user_id": uuid4(), "prompt": "Snow"}
    if editing:
        result = await media.MediaService.edit_image(**kwargs, images=((png, "image/png"),))
    else:
        result = await media.MediaService.generate_image(**kwargs)
    assert _safe_metadata(result.metadata)["usage"] == {"total_tokens": 46, "generated_images": 1}


def test_m_plan_percentages_exclude_unlimited_windows():
    pool = {"model_name": "general", "current_interval_status": 3, "current_interval_used_percent": "0%",
            "end_time": 0, "current_weekly_status": 1, "current_weekly_used_percent": "19%",
            "weekly_end_time": 1797274352477}
    window, = _windows({"base_resp": {"status_code": 0}, "model_remains": [pool]})
    assert (window.remaining_percent, window.window_seconds, window.reset_at) == (81, 604800, 1797274352)

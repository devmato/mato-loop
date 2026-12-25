import base64
import ipaddress
import json
from dataclasses import replace
from io import BytesIO
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest
from PIL import Image

from mato_loop_backend.media.video_processing import MAX_VIDEO_BYTES, MediaInfo
from mato_loop_backend.providers.base import ProviderError, VideoGenerationRequest, VideoPending
from mato_loop_backend.providers.minimax import video
from mato_loop_backend.web import fetch

_OPTIONS = {
    "api_key": "unused",
    "model": "MiniMax-H3",
    "request": VideoGenerationRequest(
        prompt="A boat on a lake", duration=5, resolution="2K", aspect_ratio="16:9",
        generate_audio=False, timeout=60,
    ),
}
_URL = "https://cdn.example.test/video.mp4?private"
_SUCCESS = {
    "status": "succeeded",
    "content": {"url": _URL},
    "usage": {"output_seconds": 5, "input_seconds": False, "other": _URL},
}


@pytest.fixture
def api(monkeypatch):
    client = httpx.AsyncClient
    handler = Mock()
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setattr(video.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(
        fetch, "_resolve_addresses", AsyncMock(return_value=(ipaddress.ip_address("8.8.8.8"),))
    )
    monkeypatch.setattr(fetch, "_request_once", AsyncMock(return_value=_response()))
    return handler


def _response(status=200, location=None):
    return fetch._Response(status, location, "video/mp4", None, None, b"sample")


async def test_frames_poll_and_return_only_verified_video_and_usage(api, monkeypatch):
    image = BytesIO()
    Image.new("RGB", (256, 256)).save(image, "PNG")
    frame = (image.getvalue(), "image/png")
    api.side_effect = [
        httpx.Response(200, json={"task_id": "123"}),
        httpx.Response(200, json={"task": {"status": "running"}}),
        httpx.Response(200, json={"task": _SUCCESS}),
    ]
    probe = Mock(return_value=MediaInfo("mp4", "video/mp4", 5000, 256, 256, 0, None))
    monkeypatch.setattr(video, "probe_video", probe)
    request = replace(_OPTIONS["request"], first_frame=frame, last_frame=frame)
    result = await video.generate_video(**(_OPTIONS | {"request": request}))

    post, *polls = [item.args[0] for item in api.call_args_list]
    assert (post.method, str(post.url)) == ("POST", "https://api.minimax.io/v2/video_generation")
    body = json.loads(post.content)
    assert body["ratio"] == "adaptive" and not body["generate_audio"]
    assert "callback_url" not in body
    assert [item["role"] for item in body["content"][1:]] == ["first_frame", "last_frame"]
    assert body["content"][1]["image_url"]["url"] == (
        "data:image/png;base64," + base64.b64encode(frame[0]).decode()
    )
    assert [(req.method, str(req.url)) for req in polls] == [
        ("GET", "https://api.minimax.io/v2/query/video_generation/123")
    ] * 2
    assert video.asyncio.sleep.await_args_list == [call(10), call(10)]
    assert fetch._request_once.await_args.args[2] == MAX_VIDEO_BYTES
    assert _OPTIONS["api_key"] not in str(fetch._request_once.await_args)
    probe.assert_called_once_with(b"sample")
    assert result == (b"sample", {"usage": {"output_seconds": 5}})


@pytest.mark.parametrize(("failure", "code"), [
    (httpx.ReadTimeout("private"), "provider.timeout"),
    (httpx.ReadError("private"), "provider.unavailable"),
    (httpx.Response(200, json={"task_id": "../private"}), "provider.invalidResponse"),
])
async def test_unconfirmed_submission_is_not_retried(api, failure, code):
    api.side_effect = [failure]
    with pytest.raises(ProviderError) as exc:
        await video.generate_video(**_OPTIONS)
    assert not isinstance(exc.value, VideoPending)
    assert exc.value.public_code == code and "private" not in str(exc.value)
    assert exc.value.params["retryable"] is False and "Do not resubmit" in exc.value.params["hint"]
    api.assert_called_once()


@pytest.mark.parametrize("failure", ["timeout", "rate_limit", "expired_download"])
async def test_interrupted_task_resumes_without_second_submission(api, failure, caplog):
    caplog.set_level("INFO", logger="httpx")
    fetch._request_once.return_value = _response(403)
    api.side_effect = [
        httpx.Response(200, json={"task_id": "resume-me"}),
        {
            "timeout": httpx.ReadTimeout("private"),
            "rate_limit": httpx.Response(429, text="private"),
            "expired_download": httpx.Response(200, json={"task": _SUCCESS}),
        }[failure],
        httpx.Response(200, json={"task": {"status": "failed", "error": {"message": "private"}}}),
    ]
    with pytest.raises(VideoPending) as pending:
        await video.generate_video(**_OPTIONS)
    assert pending.value.task_id == "resume-me"
    with pytest.raises(ProviderError) as failed:
        await video.generate_video(**_OPTIONS, task_id=pending.value.task_id)
    assert not isinstance(failed.value, VideoPending)
    assert [item.args[0].method for item in api.call_args_list] == ["POST", "GET", "GET"]
    diagnostics = str(pending.value) + str(failed.value) + caplog.text
    assert "private" not in diagnostics and "resume-me" not in diagnostics


@pytest.mark.parametrize("attack", ["private_dns", "http", "downgrade", "fake_mp4"])
async def test_untrusted_video_download_is_rejected(api, attack):
    url = _URL.replace("https:", "http:") if attack == "http" else _URL
    api.return_value = httpx.Response(200, json={"task": {**_SUCCESS, "content": {"url": url}}})
    if attack == "private_dns":
        fetch._resolve_addresses.return_value = (ipaddress.ip_address("::1"),)
    elif attack == "downgrade":
        fetch._request_once.return_value = _response(302, "http://cdn.example.test/video.mp4")
    with pytest.raises(ProviderError) as exc:
        await video.generate_video(**_OPTIONS, task_id="123")
    assert exc.value.public_code == "provider.invalidResponse"
    assert fetch._request_once.await_count == (0 if attack in {"private_dns", "http"} else 1)


@pytest.mark.parametrize(
    "invalid",
    [
        {"model": "MiniMax-H3-Lite"},
        {"model": "MiniMax-H3-Highspeed"},
        {"model": "MiniMax-H3-Max", "request": replace(_OPTIONS["request"], resolution="1080P", duration=4)},
        {"request": replace(_OPTIONS["request"], aspect_ratio="adaptive")},
        {"request": replace(_OPTIONS["request"], last_frame=(b"invalid", "image/png"))},
        {"task_id": "../other"},
    ],
)
async def test_invalid_request_never_submits(api, invalid):
    with pytest.raises(ProviderError) as exc:
        await video.generate_video(**(_OPTIONS | invalid))
    assert exc.value.public_code == "provider.configurationInvalid"
    api.assert_not_called()

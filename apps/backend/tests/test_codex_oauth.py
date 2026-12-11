import time

import httpx
import pytest

from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.codex.oauth import LoginAttempt


def _client_with(handler):
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    return lambda **kwargs: real_client(transport=transport, **kwargs)


async def test_device_code_login_uses_official_remote_flow(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == codex_oauth.CODEX_DEVICE_USER_CODE_URL
        assert request.method == "POST"
        assert request.read() == (
            f'{{"client_id":"{codex_oauth.CODEX_CLIENT_ID}"}}'.encode()
        )
        return httpx.Response(
            200,
            json={"device_auth_id": "device-id", "user_code": "ABCD-EFGH", "interval": "5"},
        )

    monkeypatch.setattr(codex_oauth.httpx, "AsyncClient", _client_with(handler))

    attempt = await codex_oauth.CodexOAuthManager().start_login()

    assert attempt.device_auth_id == "device-id"
    assert attempt.user_code == "ABCD-EFGH"
    assert attempt.verification_url == "https://auth.openai.com/codex/device"
    assert attempt.interval == 5


async def test_device_code_poll_treats_forbidden_as_pending(monkeypatch) -> None:
    monkeypatch.setattr(
        codex_oauth.httpx,
        "AsyncClient",
        _client_with(lambda _request: httpx.Response(403)),
    )
    attempt = LoginAttempt(
        id="login",
        device_auth_id="device-id",
        user_code="ABCD-EFGH",
        verification_url=codex_oauth.CODEX_DEVICE_URL,
        interval=5,
        created_at=time.time(),
        next_poll_at=0,
    )

    assert await codex_oauth.poll_device_code(attempt) is None


async def test_device_code_exchange_uses_registered_hosted_redirect(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == codex_oauth.CODEX_TOKEN_URL
        body = request.read().decode()
        assert "redirect_uri=https%3A%2F%2Fauth.openai.com%2Fdeviceauth%2Fcallback" in body
        assert "code_verifier=verifier" in body
        return httpx.Response(
            200,
            json={"access_token": "access", "refresh_token": "refresh", "expires_in": 3600},
        )

    monkeypatch.setattr(codex_oauth.httpx, "AsyncClient", _client_with(handler))

    token = await codex_oauth.exchange_code("authorization-code", "verifier")

    assert token["access"] == "access"
    assert token["refresh"] == "refresh"


@pytest.mark.parametrize(
    "limits, expected_limits",
    [
        ({"context_window": 272_000, "max_context_window": 872_000},
         {"max_model_len": 272_000, "max_context_window": 872_000}),
        ({"context_window": 272_000}, {"max_model_len": 272_000}),
        ({"max_context_window": 872_000}, {"max_context_window": 872_000}),
        ({}, {}),
        ({"context_window": None, "max_context_window": None}, {}),
        ({"context_window": 2, "max_context_window": 10_000_000},
         {"max_model_len": 2, "max_context_window": 10_000_000}),
    ],
)
async def test_codex_model_discovery_filters_and_normalizes_models(
    monkeypatch, limits, expected_limits,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/backend-api/codex/models"
        client_version = request.url.params["client_version"]
        version = tuple(map(int, client_version.split(".")))
        assert request.headers["Authorization"] == "Bearer access"
        assert request.headers["ChatGPT-Account-ID"] == "account"
        assert request.headers["originator"] == "mato-loop"
        assert request.headers["version"] == client_version
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "slug": "gpt-6-astra",
                        "display_name": "GPT-6-Astra",
                        "visibility": "list",
                        **limits,
                        "supports_parallel_tool_calls": True,
                        "input_modalities": ["text", "image"],
                        "default_reasoning_level": "medium",
                        "supports_reasoning_effort_updates": True,
                        "supported_reasoning_levels": [
                            {"effort": "low", "description": "Fast"},
                            {"effort": "medium", "description": "Balanced"},
                            {"effort": "high", "description": "Deep"},
                            {"effort": "xhigh", "description": "Extra deep"},
                            {"effort": "max", "description": "Maximum"},
                            {"effort": "ultra", "description": "Delegation"},
                            {"effort": "future", "description": "Unknown"},
                        ],
                    },
                    {"slug": "gpt-6-sol", "visibility": "list"},
                    {"slug": "gpt-6-luna", "visibility": "list"},
                    {"slug": "gpt-6.1-sol", "visibility": "list"},
                    *([
                        {"slug": "gpt-6.2-astra", "visibility": "list"},
                        {"slug": "gpt-6.2-sol", "visibility": "list"},
                    ] if version >= (0, 166, 0) else []),
                    *([
                        {
                            "slug": "gpt-6.3-astra", "visibility": "list",
                            "input_modalities": ["text", "image", "audio", "video"],
                            "service_tiers": [{"id": "priority"}],
                        },
                    ] if version >= (0, 177, 0) else []),
                    {"slug": "hidden", "visibility": "hide"},
                ]
            },
        )

    monkeypatch.setattr(codex_oauth.httpx, "AsyncClient", _client_with(handler))

    models = await codex_oauth.discover_models(
        access_token="access",
        account_id="account",
    )

    assert [model.id for model in models] == [
        "openai-codex/gpt-6-astra",
        "openai-codex/gpt-6-astra-ultrafast",
        "openai-codex/gpt-6-sol",
        "openai-codex/gpt-6-luna",
        "openai-codex/gpt-6.1-sol",
        "openai-codex/gpt-6.1-sol-ultrafast",
        "openai-codex/gpt-6.2-astra",
        "openai-codex/gpt-6.2-astra-ultrafast",
        "openai-codex/gpt-6.2-sol",
        "openai-codex/gpt-6.2-sol-ultrafast",
        "openai-codex/gpt-6.3-astra",
        "openai-codex/gpt-6.3-astra-fast",
        "openai-codex/gpt-image-2",
    ]
    assert models[-3].metadata["input_modalities"] == ["audio", "image", "text"]
    assert models[0].metadata == {
        "name": "GPT-6-Astra",
        **expected_limits,
        "supports_parallel_tool_calls": True,
        "supports_image_input": True,
        "default_reasoning_effort": "medium",
        "supports_reasoning_effort_updates": True,
        "reasoning_efforts": ["low", "medium", "high", "xhigh", "max", "ultra"],
    }
    assert models[-1].capabilities == {"image_generation", "image_editing"}
    assert models[-1].metadata == {
        "name": "GPT Image 2",
        "supports_tools": False,
        "capabilities_authoritative": True,
        "native_for_chat_provider": True,
    }


@pytest.mark.parametrize("tiers", [
    {"service_tiers": [{"id": "priority"}, {"id": "ultrafast"}, {"id": "future"}]},
    {"service_tiers": [{"id": "fast"}, {"id": "ultrafast"}]},
    {"service_tiers": [{"id": "priority"}]},
    {"additional_speed_tiers": ["fast", "ultrafast", "future"]},
])
async def test_codex_discovery_exposes_speed_tiers_as_model_aliases(monkeypatch, tiers):
    monkeypatch.setattr(
        codex_oauth.httpx, "AsyncClient", _client_with(lambda _request: httpx.Response(
            200, json={"models": [{
                "slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "visibility": "list",
                "context_window": 500_000, "supports_parallel_tool_calls": True,
                "input_modalities": ["text", "image"], "default_reasoning_level": "high",
                "supported_reasoning_levels": [{"effort": "high"}], **tiers,
            }]},
        )),
    )

    models = await codex_oauth.discover_models(access_token="access", account_id=None)

    assert [(model.id, model.metadata) for model in models[:-1]] == [
        ("openai-codex/gpt-6.1-sol", models[0].metadata),
        ("openai-codex/gpt-6.1-sol-fast", {
            **models[0].metadata, "name": "GPT-6.1 Sol Fast",
            "api_model_id": "gpt-6.1-sol", "service_tier": "priority",
        }),
        ("openai-codex/gpt-6.1-sol-ultrafast", {
            **models[0].metadata, "name": "GPT-6.1 Sol Ultrafast",
            "api_model_id": "gpt-6.1-sol", "service_tier": "ultrafast",
        }),
    ]


@pytest.mark.parametrize(
    "model",
    [
        {"name": "missing"},
        *(
            {"slug": "test", "visibility": "list", field: value}
            for field in ("context_window", "max_context_window")
            for value in (0, -1, 1, True, 1.5, 2.0, "272000", 10_000_001)
        ),
    ],
)
async def test_codex_model_discovery_rejects_invalid_payload(monkeypatch, model) -> None:
    monkeypatch.setattr(
        codex_oauth.httpx,
        "AsyncClient",
        _client_with(lambda _request: httpx.Response(200, json={"models": [model]})),
    )

    with pytest.raises(ProviderError) as exc_info:
        await codex_oauth.discover_models(access_token="access", account_id=None)

    assert exc_info.value.public_code == "provider.invalidResponse"

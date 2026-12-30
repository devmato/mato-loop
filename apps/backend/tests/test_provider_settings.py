from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import group_access
from mato_loop_backend.api.errors import ApiError, register_error_handlers
from mato_loop_backend.api.routes import providers as provider_routes
from mato_loop_backend.api.routes.providers import (
    AzureSpeechProviderRequest,
    EnabledRequest,
    MemoryPolicyRequest,
    ModelRequest,
    OpenAIProviderRequest,
    VirtualProviderRequest,
    _settings_payload,
    codex_login_status,
    codex_logout,
    create_manual_model,
    delete_model,
    delete_provider,
    get_personal_provider_policy,
    list_providers,
    save_azure_speech_provider,
    save_internal_realtime_provider,
    save_openai_provider,
    set_model_enabled,
    set_provider_enabled,
    set_provider_memory_policy,
    sync_provider_models,
    update_model,
    update_openai_provider,
)
from mato_loop_backend.api.routes.providers import (
    test_model as run_model_test,
)
from mato_loop_backend.models import ChatSession
from mato_loop_backend.providers import azure_speech
from mato_loop_backend.providers.adaptive_config import resolve_targets
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.codex import oauth as codex_oauth
from mato_loop_backend.providers.openai_compatible import DiscoveredModel, _responses_body
from mato_loop_backend.providers.realtime.settings import (
    endpoint_for_model,
    realtime_models,
    resolve_internal_stack,
)
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.providers.settings_service import (
    ProviderSettingsService,
    model_reference_available,
)
from mato_loop_backend.settings import (
    AgentProfilesSettings,
    AiProviderSettings,
    AiSettings,
    SettingsStore,
    ToolSettings,
    UserAiSettings,
)
from mato_loop_backend.settings.effective import apply_session_ai, load_effective_ai
from mato_loop_backend.settings.models import (
    GENERAL_PROFILE_ID,
    LlmProviderConfig,
    MemoryPolicy,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ModelDefaults,
    ModelDefaultsSettings,
    ModelInputModality,
    ModelOrigin,
    ReasoningEffort,
    TrustLevel,
    UserModelDefaultsSettings,
)


def _db() -> AsyncMock:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    db.scalars.return_value = Mock(all=Mock(return_value=[]))
    return db


@pytest.mark.parametrize("adapter_type", ["azure-openai-realtime", "openai-realtime"])
@pytest.mark.parametrize("scope", ["instance", "personal"])
async def test_realtime_provider_keeps_credentials_outside_settings(monkeypatch, adapter_type, scope):
    settings = AiSettings() if scope == "instance" else UserAiSettings()
    owner = uuid4() if scope == "personal" else None
    db = _db()
    _mock_settings(monkeypatch, settings)
    credential = SimpleNamespace(id=uuid4())
    store = AsyncMock(return_value=credential)
    monkeypatch.setattr(provider_routes, "store_credential", store)
    azure = adapter_type == "azure-openai-realtime"
    result = await provider_routes._save_realtime_provider(
        db, settings, provider_routes.RealtimeProviderRequest(
            name="Voice", base_url="https://voice.openai.azure.com/" if azure else "https://api.openai.com/v1",
            api_key="test-key",
        ), adapter_type, owner_id=owner,
    )
    assert settings.providers[0].owner_id == owner
    assert store.await_args.kwargs["owner_id"] == owner
    assert result["providers"][0]["hasCredential"] is True
    assert "test-key" not in str(result)
    assert result["providers"][0]["config"]["baseUrl"].endswith("/openai/v1" if azure else "/v1")


def _mock_settings(monkeypatch, settings: AiSettings) -> ModelDefaultsSettings:
    defaults = ModelDefaultsSettings(**settings.model_dump(include=set(ModelDefaults.model_fields)))
    async def load(_db, settings_type, **_kwargs):
        if settings_type is AiProviderSettings:
            return settings
        if settings_type is AgentProfilesSettings:
            return AgentProfilesSettings()
        return ToolSettings()

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(side_effect=lambda _db, kind, **_kw: defaults if kind is ModelDefaultsSettings else None))
    monkeypatch.setattr(SettingsStore, "list_user_scopes", AsyncMock(return_value=[]))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    return defaults


@pytest.mark.parametrize("scope", ["instance", "personal"])
@pytest.mark.parametrize("capability", [ModelCapability.CHAT, ModelCapability.DECISION])
async def test_adaptive_provider_and_model_api(monkeypatch, scope, capability):
    db = _db()
    user = SimpleNamespace(id=uuid4(), is_admin=scope == "instance")
    shared = LlmProviderConfig(name="Shared", adapter_type="openai-compatible")
    classifier = ModelConfig(provider_id=shared.id, model_id="small", supports_tools=False, capabilities={capability})
    instance = AiProviderSettings(providers=[shared], models=[classifier])
    personal = UserAiSettings()
    settings = instance if scope == "instance" else personal
    direct = LlmProviderConfig(name="Direct", adapter_type="openai-compatible")
    chat = ModelConfig(provider_id=direct.id, model_id="kimi-for-coding")
    settings.providers.append(direct)
    settings.models.append(chat)

    async def load(_db, kind, **_kwargs):
        return {AiProviderSettings: instance, UserAiSettings: personal}.get(kind)

    _mock_settings(monkeypatch, instance)
    monkeypatch.setattr(SettingsStore, "load", load)
    monkeypatch.setattr(SettingsStore, "load_optional", load)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(provider_routes.router)
    app.dependency_overrides[provider_routes.get_db_session] = lambda: db
    app.dependency_overrides[provider_routes.require_user] = lambda: user
    provider_body = {"name": "Adaptive", "enabled": True, "memoryPolicy": "deny", "trustLevel": "private"}
    routes = {
        role: {"model_id": str(chat.id), "reasoning_effort": effort}
        for role, effort in (("fast", "low"), ("thorough", "high"), ("expert", "max"))
    }
    routes["classifier"] = {"model_id": str(classifier.id), "reasoning_effort": None}
    body = {"modelId": "auto", "name": "Auto", "enabled": True, "config": routes}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", params={"scope": scope},
    ) as client:
        created = await client.post("/providers/adaptive", json=provider_body)
        assert created.status_code == 201
        provider_id = created.json()["providerId"]
        path = f"/providers/configuration/{provider_id}"
        updated = await client.put(f"/providers/{provider_id}/adaptive", json={**provider_body, "name": "Router"})
        provider = updated.json()["providers"][-1]
        assert provider["name"] == "Router" and provider["trustLevel"] == "private"
        assert provider["config"] == {} and provider["memoryPolicy"] == "deny"
        assert not provider["hasCredential"]
        created = await client.post(f"{path}/models", json=body)
        assert created.status_code == 201
        model_id = created.json()["models"][-1]["id"]
        model_path = f"/providers/models/{model_id}"
        updated = await client.put(model_path, json={**body, "name": "Routing"})
        assert updated.json()["models"][-1]["name"] == "Routing"
        data = (await client.get("/providers")).json()
        items = data.get("availableModels", data["models"])
        assert [item["id"] for item in items if item["adaptiveTarget"]] == [str(classifier.id), str(chat.id)]
        if capability == ModelCapability.DECISION:
            assert items[0]["executableCapabilities"] == ["decision"] and not items[0]["agentAvailable"]
            invalid = {**routes, "classifier": {"model_id": str(classifier.id), "reasoning_effort": "low"}}
            assert (await client.put(model_path, json={**body, "config": invalid})).status_code == 400
            mixed = {"model_id": "invalid", "capabilities": ["decision", "chat"]}
            rejected = await client.post(f"/providers/configuration/{direct.id}/models", json=mixed)
            assert rejected.json()["error"]["code"] == "provider.modelCapabilityUnavailable"
        assert data["models"][-1]["config"] == routes
        assert data["models"][-1]["agentAvailable"]
        assert (await client.post(f"{path}/models/sync")).status_code == 400
        assert (await client.post(f"{model_path}/test")).status_code == 409
        forged = await client.put(f"/providers/models/{chat.id}", json=body)
        assert forged.json()["error"]["code"] == "provider.configurationInvalid"
        for target in (classifier.id, model_id, uuid4()):
            invalid = {**routes, "fast": {"model_id": str(target)}}
            rejected = await client.put(model_path, json={**body, "config": invalid})
            assert rejected.json()["error"]["code"] == "provider.configurationInvalid"
        assert (await client.delete(path)).status_code == 204
        assert settings.models[-1] == chat


def test_adaptive_resolution_rechecks_effective_scope_and_all_bindings():
    from mato_loop_backend.agent.adaptive import virtual_target

    direct = LlmProviderConfig(name="Local", adapter_type="lemonade")
    target = ModelConfig(provider_id=direct.id, model_id="qwen3.8-27b")
    binding = {"model_id": str(target.id), "reasoning_effort": "low"}
    provider = LlmProviderConfig(name="Router", adapter_type="adaptive", config={"classifier": binding})
    model = ModelConfig(
        provider_id=provider.id, model_id="auto",
        config={role: binding.copy() for role in ("fast", "thorough", "expert")},
    )
    ai = AiSettings(providers=[direct, provider], models=[target, model])
    assert provider.config == {} and model.config["classifier"] == binding
    provider.memory_policy = MemoryPolicy.DENY
    provider.trust_level = TrustLevel.PUBLIC
    provider.pseudonymization_enabled = True
    target.trust_level = TrustLevel.PRIVATE
    target.pseudonymization_enabled = False
    routed = virtual_target(ai, str(model.id), target)
    assert (routed.trust_level, routed.memory_policy, routed.pseudonymization_enabled) == (
        TrustLevel.PUBLIC, MemoryPolicy.DENY, True,
    )
    assert target.trust_level == TrustLevel.PRIVATE and target.pseudonymization_enabled is False
    assert resolve_targets(ai, provider, model) == {
        role: (target, ReasoningEffort.LOW) for role in ("classifier", "fast", "thorough", "expert")
    }
    direct.owner_id = uuid4()
    with pytest.raises(ValueError):
        resolve_targets(ai, provider, model)
    direct.owner_id = None
    target.enabled = False
    assert not _settings_payload(ai)["models"][-1]["agentAvailable"]
    target.enabled = True
    model.config["expert"]["reasoning_effort"] = "max"
    with pytest.raises(ValueError):
        resolve_targets(ai, provider, model)
    del model.config["expert"]
    with pytest.raises(ValueError):
        resolve_targets(ai, provider, model)


@pytest.fixture
def internal_voice_inventory():
    lemonade = LlmProviderConfig(
        name="Local ASR", adapter_type="lemonade", config={"base_url": "http://lemonade/v1"},
    )
    azure = LlmProviderConfig(
        name="Azure Speech", adapter_type="azure-speech", credential_id=uuid4(),
        config={"base_url": "https://speech.cognitiveservices.azure.com"},
    )
    compatible = LlmProviderConfig(
        name="Compatible", adapter_type="openai-compatible",
        config={"base_url": "https://models.example/v1"},
    )
    asr = ModelConfig(provider_id=lemonade.id, model_id="asr", capabilities={ModelCapability.AUDIO_TRANSCRIPTION})
    chat = ModelConfig(provider_id=compatible.id, model_id="chat", supports_tools=True)
    tts = ModelConfig(provider_id=compatible.id, model_id="tts", capabilities={ModelCapability.SPEECH_GENERATION})
    azure_asr = ModelConfig(
        provider_id=azure.id, model_id=azure_speech.MODEL_ID,
        capabilities={ModelCapability.AUDIO_TRANSCRIPTION},
    )
    azure_tts = ModelConfig(
        provider_id=azure.id, model_id=azure_speech.SPEECH_MODEL_ID,
        capabilities={ModelCapability.SPEECH_GENERATION},
        discovery_metadata={"speech_voices": ["de-DE-KatjaNeural"]},
    )
    settings = AiSettings(
        providers=[lemonade, azure, compatible], models=[asr, chat, tts, azure_asr, azure_tts],
        audio_transcription_model_id=azure_asr.id, speech_generation_model_id=azure_tts.id,
    )
    payload = provider_routes.InternalRealtimeModelRequest(
        name="Voice", asr_model_id=asr.id, chat_model_id=chat.id, tts_model_id=tts.id, voice="nova",
    )
    return settings, payload


async def test_internal_realtime_provider_crud(monkeypatch, internal_voice_inventory) -> None:
    settings, payload = internal_voice_inventory
    defaults = _mock_settings(monkeypatch, settings)
    db = _db()
    store = AsyncMock()
    monkeypatch.setattr(provider_routes, "store_credential", store)

    for owner in settings.providers:
        if owner.adapter_type != "azure-speech":
            owner.trust_level = TrustLevel.PRIVATE
    created = await save_internal_realtime_provider(
        VirtualProviderRequest(name="Voice", trust_level=TrustLevel.PRIVATE), db,
    )
    configured = settings.providers[-1]
    assert not any(item.provider_id == configured.id for item in settings.models)
    await create_manual_model(configured.id, payload, db)
    generated = settings.models[-1]
    assert created["providerId"] == str(configured.id)
    assert configured.config == {}
    assert generated.config == {
        "asr_model_id": str(payload.asr_model_id), "chat_model_id": str(payload.chat_model_id),
        "tts_model_id": str(payload.tts_model_id), "voice": "nova",
    }
    assert created["providers"][-1]["hasCredential"] is False
    store.assert_not_awaited()
    assert model_reference_available(settings, "realtime_model_id", generated.id)
    defaults.realtime_model_id = generated.id
    await provider_routes.update_internal_realtime_provider(
        configured.id, VirtualProviderRequest(name="Renamed provider", trust_level=TrustLevel.PRIVATE), db,
    )

    await create_manual_model(configured.id, payload.model_copy(update={"name": "Other voice"}), db)
    alternate = settings.models[-1]
    next(item for item in settings.models if item.id == payload.chat_model_id).model_id = "qwen4-35b-a3b"
    updated = await update_model(generated.id, provider_routes.InternalRealtimeModelRequest.model_validate({
        "name": "Azure-backed voice", "asrModelId": settings.audio_transcription_model_id,
        "chatModelId": payload.chat_model_id, "ttsModelId": settings.speech_generation_model_id,
        "voice": "de-DE-KatjaNeural", "reasoningEffort": "none",
    }), db)
    by_id = {item["id"]: item for item in updated["models"]}
    assert by_id[str(generated.id)]["config"] == {
        "asrModelId": str(settings.audio_transcription_model_id), "chatModelId": str(payload.chat_model_id),
        "ttsModelId": str(settings.speech_generation_model_id), "voice": "de-DE-KatjaNeural",
        "reasoningEffort": "none",
    }
    assert by_id[str(alternate.id)]["config"]["voice"] == "nova"
    assert by_id[str(generated.id)]["executableCapabilities"] == ["realtime_audio"]
    assert by_id[str(generated.id)]["effectiveTrustLevel"] == "public"
    assert by_id[str(alternate.id)]["effectiveTrustLevel"] == "private"
    await update_model(alternate.id, payload.model_copy(update={"enabled": False}), db)
    assert not model_reference_available(settings, "realtime_model_id", alternate.id)
    assert defaults.realtime_model_id == generated.id
    reset = await update_model(generated.id, payload, db)
    assert "reasoningEffort" not in next(item["config"] for item in reset["models"] if item["id"] == str(generated.id))

    with pytest.raises(ApiError) as rejected:
        await update_model(generated.id, ModelRequest(model_id="arbitrary"), db)
    assert (rejected.value.status_code, rejected.value.code) == (409, "provider.modelCapabilityUnavailable")
    with pytest.raises(ApiError) as rejected:
        await sync_provider_models(configured.id, db)
    assert (rejected.value.status_code, rejected.value.code) == (400, "provider.discoveryUnsupported")
    await delete_model(alternate.id, db)
    assert defaults.realtime_model_id == generated.id

    await delete_provider(configured.id, db)
    assert configured not in settings.providers and generated not in settings.models
    assert defaults.realtime_model_id is None


@pytest.mark.parametrize("invalid_target", ["nonstreaming-chat", "no-tools", "implicit-tts", "lemonade-tts", "decision", "effort"])
async def test_internal_realtime_rejects_unsupported_components(
    monkeypatch, internal_voice_inventory, invalid_target,
) -> None:
    settings, payload = internal_voice_inventory
    _mock_settings(monkeypatch, settings)
    db = _db()
    await save_internal_realtime_provider(VirtualProviderRequest(name="Voice"), db)
    SettingsStore.save.reset_mock()
    if invalid_target == "effort":
        next(item for item in settings.models if item.id == payload.chat_model_id).model_id = "qwen4-35b-a3b"
        payload = provider_routes.InternalRealtimeModelRequest.model_validate({**payload.model_dump(), "reasoning_effort": "high"})
    elif invalid_target == "decision":
        next(item for item in settings.models if item.id == payload.chat_model_id).capabilities = {ModelCapability.DECISION}
    elif invalid_target == "nonstreaming-chat":
        next(item for item in settings.models if item.id == payload.chat_model_id).supports_streaming = False
    elif invalid_target == "no-tools":
        next(item for item in settings.models if item.id == payload.chat_model_id).supports_tools = False
    else:
        tts = next(item for item in settings.models if item.id == payload.tts_model_id)
        if invalid_target == "implicit-tts":
            tts.capabilities = {ModelCapability.CHAT}
        else:
            tts.provider_id = next(item.id for item in settings.providers if item.adapter_type == "lemonade")

    with pytest.raises(ApiError) as rejected:
        await create_manual_model(settings.providers[-1].id, payload, db)
    assert (rejected.value.status_code, rejected.value.code) == (400, "provider.configurationInvalid")
    SettingsStore.save.assert_not_awaited()


@pytest.mark.parametrize("mutation", ["disable-asr-provider", "delete-tts"])
async def test_internal_realtime_does_not_fall_back_to_media_defaults(
    monkeypatch, internal_voice_inventory, mutation,
) -> None:
    settings, payload = internal_voice_inventory
    defaults = _mock_settings(monkeypatch, settings)
    db = _db()
    await save_internal_realtime_provider(VirtualProviderRequest(name="Voice"), db)
    configured = settings.providers[-1]
    await create_manual_model(configured.id, payload, db)
    generated = settings.models[-1]
    alternate = payload.model_copy(update={
        "asr_model_id": settings.audio_transcription_model_id,
        "tts_model_id": settings.speech_generation_model_id,
        "voice": "de-DE-KatjaNeural",
    })
    await create_manual_model(configured.id, alternate, db)
    alternate_id = settings.models[-1].id
    defaults.realtime_model_id = generated.id
    stack = resolve_internal_stack(settings, configured, generated)
    assert stack is not None
    targets = stack.targets
    assert tuple(model.id for model, _ in targets) == (payload.asr_model_id, payload.chat_model_id, payload.tts_model_id)

    if mutation == "disable-asr-provider":
        await set_provider_enabled(targets[0][1].id, EnabledRequest(enabled=False), db)
    else:
        await delete_model(payload.tts_model_id, db)

    assert resolve_internal_stack(settings, configured, generated) is None
    assert not model_reference_available(settings, "realtime_model_id", generated.id)
    effective = await load_effective_ai(db, uuid4())
    assert effective.realtime_model_id == generated.id
    assert model_reference_available(effective, "realtime_model_id", alternate_id)
    capabilities = {item["id"]: item["executableCapabilities"] for item in _settings_payload(effective)["models"]}
    assert capabilities[str(generated.id)] == []


async def test_internal_realtime_personal_targets_use_effective_owner_scope(monkeypatch, internal_voice_inventory) -> None:
    instance, payload = internal_voice_inventory
    user = SimpleNamespace(id=uuid4(), is_admin=False)
    admin = SimpleNamespace(id=uuid4(), is_admin=True)
    personal_provider = LlmProviderConfig(
        name="Personal chat", adapter_type="openai-compatible",
        config={"base_url": "https://personal.example/v1"},
    )
    personal_chat = ModelConfig(provider_id=personal_provider.id, model_id="personal-chat")
    personal = UserAiSettings(providers=[personal_provider], models=[personal_chat])
    payload = payload.model_copy(update={"chat_model_id": personal_chat.id})
    _mock_settings(monkeypatch, instance)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=lambda _db, kind, **_kw: (
        personal if kind is UserAiSettings else instance
    )))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(side_effect=lambda _db, kind, **kw: (
        personal if kind is UserAiSettings and kw.get("user_id") == user.id else None
    )))
    db = _db()
    provider_payload = VirtualProviderRequest(name="Voice")
    await save_internal_realtime_provider(provider_payload, db, user=admin)

    with pytest.raises(ApiError) as rejected:
        await create_manual_model(instance.providers[-1].id, payload, db, user=admin)
    assert (rejected.value.status_code, rejected.value.code) == (400, "provider.configurationInvalid")

    await save_internal_realtime_provider(provider_payload, db, scope="personal", user=user)
    created = await create_manual_model(personal.providers[-1].id, payload, db, scope="personal", user=user)
    assert created["models"][-1]["executableCapabilities"] == ["realtime_audio"]
    model_id = personal.models[-1].id
    effective = await load_effective_ai(db, user.id)
    assert model_reference_available(effective, "realtime_model_id", model_id)
    internal = next(item for item in effective.providers if item.id == personal.providers[-1].id)
    virtual = next(item for item in effective.models if item.id == model_id)
    assert internal.owner_id == user.id
    assert resolve_internal_stack(effective, internal.model_copy(update={"owner_id": None}), virtual) is None
    assert resolve_internal_stack(effective, internal.model_copy(update={"owner_id": admin.id}), virtual) is None
    assert not model_reference_available(await load_effective_ai(db, admin.id), "realtime_model_id", model_id)
    assert not model_reference_available(
        await load_effective_ai(db, user.id, include_personal=False), "realtime_model_id", model_id,
    )


async def test_provider_create_needs_no_model_and_accepts_camel_case(monkeypatch) -> None:
    settings = AiSettings()
    db = _db()
    _mock_settings(monkeypatch, settings)

    payload = OpenAIProviderRequest.model_validate(
        {
            "name": "Local",
            "baseUrl": "http://localhost:11434/v1",
            "apiType": "responses",
            "apiKey": None,
        }
    )
    result = await save_openai_provider(payload, db)

    assert settings.models == []
    assert settings.default_model_id is None
    assert settings.providers[0].trust_level == "public"
    assert settings.providers[0].pseudonymization_enabled is True
    assert result["providers"][0]["config"] == {
        "baseUrl": "http://localhost:11434/v1",
        "apiType": "responses",
    }
    assert result["providerId"] == str(settings.providers[0].id)
    assert result["providers"][0]["memoryPolicy"] == "inherit"


async def test_github_copilot_token_is_stored_separately_and_can_be_removed(monkeypatch):
    settings = AiSettings()
    db = _db()
    _mock_settings(monkeypatch, settings)
    credential_id = uuid4()
    store = AsyncMock(return_value=SimpleNamespace(id=credential_id))
    delete = AsyncMock()
    monkeypatch.setattr(provider_routes, "store_credential", store)
    monkeypatch.setattr(provider_routes, "delete_credential", delete)
    payload = provider_routes.GitHubCopilotProviderRequest(name="Copilot", api_key="github_pat_test")

    created = await provider_routes.save_github_copilot_provider(payload, db)
    provider, = settings.providers
    assert created["providerId"] == str(provider.id)
    assert store.await_args.kwargs["payload"] == {"api_key": "github_pat_test"}
    assert "github_pat_test" not in settings.model_dump_json() + str(created)
    assert created["providers"][0]["config"] == {}

    updated = await update_openai_provider(provider.id, payload.model_copy(update={
        "api_key": None, "remove_api_key": True,
    }), db)
    delete.assert_awaited_once_with(db, credential_id, owner_id=None)
    assert updated["providers"][0]["hasCredential"] is False


@pytest.mark.parametrize("adapter_type", ["openai-codex", "github-copilot"])
async def test_provider_websocket_can_be_disabled_and_saved(monkeypatch, adapter_type):
    provider = LlmProviderConfig(name="Test", adapter_type=adapter_type)
    settings = AiSettings(providers=[provider])
    db = _db()
    _mock_settings(monkeypatch, settings)
    payload = {"name": "Test", "websocketEnabled": False}
    if adapter_type == "openai-codex":
        policy = provider_routes.ProviderPolicyRequest.model_validate({
            **payload, "trustLevel": "public", "pseudonymizationEnabled": True,
            "memoryPolicy": "inherit",
        })
        result = await provider_routes.set_provider_policy(provider.id, policy, db)
    else:
        update = provider_routes.GitHubCopilotProviderRequest.model_validate(payload)
        result = await update_openai_provider(provider.id, update, db)
    assert result["providers"][0]["websocketEnabled"] is False
    assert AiSettings.model_validate_json(settings.model_dump_json()).providers[0].websocket_enabled is False


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://speech.cognitiveservices.azure.com",
        "https://speech.cognitiveservices.azure.com/speechtotext",
        "https://speech.cognitiveservices.azure.com?key=secret",
        "https://speech.cognitiveservices.azure.com#fragment",
        "https://user:password@speech.cognitiveservices.azure.com",
    ],
)
def test_azure_endpoint_requires_https_origin(endpoint):
    with pytest.raises(ValidationError):
        AzureSpeechProviderRequest(name="Azure", base_url=endpoint)


@pytest.mark.parametrize("scope", ["instance", "personal"])
async def test_azure_provider_stores_scoped_key_outside_settings(monkeypatch, scope):
    settings = AiSettings() if scope == "instance" else UserAiSettings()
    owner_id = None if scope == "instance" else uuid4()
    db = _db()
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(
        provider_routes, "_load_scoped_ai", AsyncMock(return_value=(settings, owner_id))
    )
    credential = SimpleNamespace(id=uuid4())
    store = AsyncMock(return_value=credential)
    monkeypatch.setattr(provider_routes, "store_credential", store)
    result = await save_azure_speech_provider(
        AzureSpeechProviderRequest.model_validate({
            "name": "Azure", "baseUrl": "https://speech.cognitiveservices.azure.com/",
            "apiKey": "test-key",
        }),
        db, scope=scope,
    )
    provider = settings.providers[0]
    assert provider.adapter_type == "azure-speech"
    assert provider.owner_id == owner_id
    assert provider.credential_id == credential.id
    assert provider.trust_level == "public"
    assert provider.pseudonymization_enabled is True
    assert provider.config == {"base_url": "https://speech.cognitiveservices.azure.com"}
    assert "test-key" not in settings.model_dump_json() + str(result)
    assert result["providers"][0]["hasCredential"] is True
    store.assert_awaited_once_with(
        db, owner_id=owner_id, kind="azure-speech-api-key", label="Azure",
        payload={"api_key": "test-key"}, credential=None,
    )


async def test_azure_provider_update_preserves_key_and_removal_clears_default(monkeypatch):
    provider = LlmProviderConfig(
        name="Azure", adapter_type="azure-speech", credential_id=uuid4(),
        config={"base_url": "https://speech.cognitiveservices.azure.com"},
    )
    model = ModelConfig(
        provider_id=provider.id, model_id=azure_speech.MODEL_ID,
        capabilities={ModelCapability.AUDIO_TRANSCRIPTION},
    )
    settings = AiSettings(
        providers=[provider], models=[model], audio_transcription_model_id=model.id
    )
    defaults = _mock_settings(monkeypatch, settings)
    db = _db()
    key_id = provider.credential_id
    payload = OpenAIProviderRequest.model_validate({
        "name": "Azure renamed", "baseUrl": "https://speech.cognitiveservices.azure.com"
    })
    await update_openai_provider(provider.id, payload, db)
    assert provider.name == "Azure renamed"
    assert provider.credential_id == key_id
    assert defaults.audio_transcription_model_id == model.id
    delete = AsyncMock()
    monkeypatch.setattr(provider_routes, "delete_credential", delete)
    await update_openai_provider(
        provider.id,
        AzureSpeechProviderRequest(
            name="Azure", base_url="https://speech.cognitiveservices.azure.com",
            remove_api_key=True,
        ),
        db,
    )
    delete.assert_awaited_once_with(db, key_id, owner_id=None)
    assert provider.credential_id is None
    assert defaults.audio_transcription_model_id is None


async def test_azure_update_revalidates_union_payload_for_actual_provider(monkeypatch):
    provider = LlmProviderConfig(
        name="Azure", adapter_type="azure-speech", credential_id=uuid4()
    )
    _mock_settings(monkeypatch, AiSettings(providers=[provider]))
    with pytest.raises(ApiError) as error:
        await update_openai_provider(
            provider.id,
            OpenAIProviderRequest(name="Azure", base_url="http://unsafe.test/v1"),
            _db(),
        )
    assert error.value.code == "provider.configurationInvalid"


async def test_azure_sync_creates_disabled_transcription_only_model(monkeypatch):
    provider = LlmProviderConfig(
        name="Azure", adapter_type="azure-speech", credential_id=uuid4()
    )
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    discovered = DiscoveredModel(
        id=azure_speech.MODEL_ID, name="Azure Speech Fast Transcription",
        capabilities={ModelCapability.AUDIO_TRANSCRIPTION},
        input_modalities={ModelInputModality.AUDIO},
        supports_tools=False, supports_parallel_tool_calls=False,
        capabilities_authoritative=True,
    )
    monkeypatch.setattr(
        ProviderService, "discover_models", AsyncMock(return_value=[discovered])
    )
    result = await sync_provider_models(provider.id, _db())
    model = settings.models[0]
    assert model.enabled is False
    assert model.capabilities == {ModelCapability.AUDIO_TRANSCRIPTION}
    assert model.supports_tools is False
    assert model.supports_streaming is False
    assert result["models"][0]["agentAvailable"] is False


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:secret@provider.test/v1",
        "https://provider.test/v1?token=secret",
        "https://provider.test/v1#fragment",
    ],
)
def test_provider_base_url_rejects_embedded_secrets(base_url: str) -> None:
    with pytest.raises(ValidationError):
        OpenAIProviderRequest(name="Unsafe", base_url=base_url)


async def test_provider_update_preserves_credential_and_models(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        credential_id="b943ac10-b63e-4a08-a0ee-8792cf198d1f",
        config={"base_url": "http://localhost:11434/v1", "api_type": "chat_completions"},
    )
    model = ModelConfig(provider_id=provider.id, model_id="old-model", name="Alt")
    settings = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    db = _db()
    _mock_settings(monkeypatch, settings)
    before = model.model_dump()

    await update_openai_provider(
        provider.id,
        OpenAIProviderRequest(
            name="Local updated",
            base_url="http://localhost:11434/v2",
            api_type="responses",
            api_key="",
        ),
        db,
    )

    assert str(provider.credential_id) == "b943ac10-b63e-4a08-a0ee-8792cf198d1f"
    assert provider.name == "Local updated"
    assert provider.config["api_type"] == "responses"
    assert model.model_dump() == before
    db.get.assert_not_awaited()


@pytest.mark.parametrize("adapter", ["anthropic", "github-copilot", "openai-compatible", "lemonade"])
async def test_replacing_api_key_changes_native_replay_identity(monkeypatch, adapter):
    original = SimpleNamespace(id=uuid4())
    provider = LlmProviderConfig(name="Test", adapter_type=adapter, credential_id=original.id)
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    model = ModelConfig(provider_id=provider.id, model_id="test", discovery_metadata={"copilot_api_type": "responses"})
    options = dict(provider=provider, model=model, tools=[], messages=[], pseudonymization_enabled=False)
    first = await ProviderService.prepare_request(**options)

    async def store(_db, *, credential, **_values):
        return credential or SimpleNamespace(id=uuid4())

    db = _db()
    delete = AsyncMock()
    await ProviderSettingsService.save_configured_provider(
        db, settings, provider_config=provider, adapter_type=adapter, credential_kind=f"{adapter}-api-key",
        name=provider.name, config=provider.config, api_key="replacement", remove_api_key=False,
        trust_level=provider.trust_level, pseudonymization_enabled=provider.pseudonymization_enabled,
        memory_policy=provider.memory_policy, load_credential=AsyncMock(return_value=original),
        store_credential=store, delete_credential=delete,
    )
    changed = await ProviderService.prepare_request(**options)
    assert changed.request.continuation_scope["credentialId"] != first.request.continuation_scope["credentialId"]
    delete.assert_awaited_once_with(db, original.id, owner_id=None)


async def test_provider_memory_policy_can_be_updated(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)

    result = await set_provider_memory_policy(
        provider.id, MemoryPolicyRequest(memory_policy=MemoryPolicy.DENY), _db()
    )

    assert provider.memory_policy == MemoryPolicy.DENY
    assert result["providers"][0]["memoryPolicy"] == "deny"


async def test_provider_transport_change_invalidates_discovered_models(monkeypatch) -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        config={"base_url": "http://localhost:11434/v1", "api_type": "chat_completions"},
        models_last_synced_at="2026-07-19T10:00:00Z",
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id="old-model",
        origin=ModelOrigin.DISCOVERED,
    )
    settings = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    defaults = _mock_settings(monkeypatch, settings)

    await update_openai_provider(
        provider.id,
        OpenAIProviderRequest(name="Local", base_url="http://localhost:11434/v2"),
        _db(),
    )

    assert provider.models_last_synced_at is None
    assert model.availability == ModelAvailability.MISSING
    assert defaults.default_model_id is None


async def test_update_openai_provider_rejects_other_adapter(monkeypatch) -> None:
    provider = LlmProviderConfig(name="ChatGPT Codex", adapter_type="openai-codex")
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)

    with pytest.raises(ApiError) as exc_info:
        await update_openai_provider(
            provider.id,
            OpenAIProviderRequest(
                name="Falscher Adapter",
                base_url="https://api.example.com/v1",
            ),
            _db(),
        )

    assert exc_info.value.code == "provider.notFound"


async def test_sync_adds_updates_and_removes_missing_discovered_models(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    manual = ModelConfig(provider_id=provider.id, model_id="same", name="Manuell")
    present = ModelConfig(
        provider_id=provider.id,
        model_id="present",
        enabled=True,
        origin=ModelOrigin.DISCOVERED,
        availability=ModelAvailability.MISSING,
        context_window_tokens=32_000,
        max_output_tokens=2_000,
    )
    missing = ModelConfig(
        provider_id=provider.id,
        model_id="gone",
        enabled=True,
        origin=ModelOrigin.DISCOVERED,
    )
    settings = AiSettings(
        providers=[provider],
        models=[manual, present, missing],
        default_model_id=missing.id,
    )
    db = _db()
    defaults = _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(
        ProviderService,
        "discover_models",
        AsyncMock(
            return_value=[
                DiscoveredModel(id="same", owned_by="vendor"),
                DiscoveredModel(id="present", owned_by="vendor"),
                DiscoveredModel(
                    id="opaque/vendor:model@1",
                    name="Opaque",
                    max_model_len=8_192,
                ),
            ]
        ),
    )
    present_id = present.id

    result = await sync_provider_models(provider.id, db)

    assert manual.origin == ModelOrigin.MANUAL
    assert manual.name == "Manuell"
    assert manual.last_seen_at is None
    assert present.id == present_id
    assert present.enabled is True
    assert present.context_window_tokens == 32_000
    assert present.availability == ModelAvailability.AVAILABLE
    assert present.last_seen_at is not None
    assert present.discovery_metadata == {"owned_by": "vendor"}
    assert missing not in settings.models
    added = next(item for item in settings.models if item.model_id == "opaque/vendor:model@1")
    assert added.origin == ModelOrigin.DISCOVERED
    assert added.enabled is False
    assert added.name == "Opaque"
    assert added.context_window_tokens == 8_192
    assert added.discovered_context_window_tokens == 8_192
    assert added.use_discovered_context_window is True
    assert added.max_output_tokens is None
    assert added.discovered_max_output_tokens is None
    assert defaults.default_model_id is None
    assert provider.models_last_synced_at is not None
    assert result["models"][-1]["modelId"] == "opaque/vendor:model@1"


def test_openai_realtime_sync_recognizes_releases_and_respects_overrides():
    provider = LlmProviderConfig(
        name="OpenAI", adapter_type="openai-compatible", credential_id=uuid4(),
        config={"base_url": "https://api.openai.com/v1", "api_type": "responses"},
    )
    old = ModelConfig(provider_id=provider.id, model_id="gpt-realtime-2.1", origin=ModelOrigin.DISCOVERED)
    custom = ModelConfig(
        provider_id=provider.id, model_id="gpt-realtime-1.5", origin=ModelOrigin.DISCOVERED,
        capabilities=set(), discovery_metadata={"capabilities_overridden": True},
    )
    settings = AiSettings(providers=[provider], models=[old, custom])
    discovered = [DiscoveredModel(id=name) for name in (
        old.model_id, custom.model_id, "gpt-realtime", "gpt-realtime-mini-2025-12-15",
        "gpt-realtime-2.1-mini", "gpt-realtime-9.4", "gpt-realtime-9.4-mini-2030-01-01",
    )]
    for _ in range(2):
        ProviderSettingsService._reconcile_discovered_models(settings, provider, discovered)
    assert not custom.capabilities
    assert all(m.capabilities == {ModelCapability.REALTIME_AUDIO} and m.supports_tools for m in settings.models if m != custom)
    assert [m.id for m, _, _ in realtime_models(settings)] == [old.id]
    configured = _settings_payload(settings)
    assert configured["providers"][0]["supportsRealtime"] and "marin" in configured["providers"][0]["realtimeVoices"]
    redacted = _settings_payload(settings, include_configuration=False)
    assert "realtimeVoices" not in redacted["providers"][0]
    public = redacted["models"][0]
    assert public["voiceTransport"] == "webrtc"
    assert public["executableCapabilities"] == ["realtime_audio"] and not public["agentAvailable"]


def test_realtime_catalog_capabilities_take_precedence_over_names():
    provider = LlmProviderConfig(name="OpenAI", adapter_type="openai-compatible", credential_id=uuid4(),
                                 config={"base_url": "https://api.openai.com/v1"})
    settings = AiSettings(providers=[provider])
    entries = [DiscoveredModel(id="future", capabilities=["realtime_audio"], supports_tools=True),
               DiscoveredModel(id="gpt-realtime-2", capabilities=["audio_transcription"]),
               DiscoveredModel(id="gpt-realtime-2.1")]
    ProviderSettingsService._reconcile_discovered_models(settings, provider, entries)
    for item in settings.models:
        item.enabled = True
    entries[-1] = DiscoveredModel(id=entries[-1].id, supports_tools=False)
    ProviderSettingsService._reconcile_discovered_models(settings, provider, entries)
    assert [m.model_id for m, _, _ in realtime_models(settings)] == ["future"]
    assert settings.models[1].capabilities == {ModelCapability.AUDIO_TRANSCRIPTION}


@pytest.mark.parametrize("base_url,model_id", [
    ("https://api.openai.com.invalid/v1", "gpt-realtime"),
    ("https://local/v1", "gpt-realtime-2.1"),
    ("https://api.openai.com/v1", "gpt-live-1.2"),
    ("https://api.openai.com/v1", "gpt-realtime-transcribe"),
    ("https://api.openai.com/v1", "gpt-realtime-translate"),
    ("https://api.openai.com/v1", "gpt-realtime-2.1-unknown"),
])
def test_openai_voice_requires_official_conversational_model(base_url, model_id):
    provider = LlmProviderConfig(name="Test", adapter_type="openai-compatible", credential_id=uuid4(), config={"base_url": base_url})
    settings = AiSettings(providers=[provider])
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [DiscoveredModel(id=model_id)])
    assert not any(ModelCapability.REALTIME_AUDIO in model.capabilities for model in settings.models)
    model = ModelConfig(provider_id=provider.id, model_id=model_id, capabilities={ModelCapability.REALTIME_AUDIO})
    settings.models = [model]
    assert not list(realtime_models(settings))
    with pytest.raises(ProviderError):
        endpoint_for_model(provider, model)


async def test_manual_realtime_reuses_openai_api_connection_without_chat(monkeypatch):
    provider = LlmProviderConfig(
        name="OpenAI", adapter_type="openai-compatible", config={"base_url": "https://api.openai.com/v1/"},
    )
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    await create_manual_model(provider.id, ModelRequest(model_id="gpt-realtime-2.1"), _db())
    assert not list(realtime_models(settings))
    provider.credential_id = uuid4()
    (model, owner, stack), = realtime_models(settings)
    assert owner == provider and stack is None and model_reference_available(settings, "realtime_model_id", model.id)
    assert endpoint_for_model(owner, model).adapter == "openai-realtime"
    assert (model.realtime_voice, model.realtime_transcription_model) == ("marin", "gpt-4o-mini-transcribe")
    with pytest.raises(ApiError, match="provider.modelCapabilityUnavailable"):
        await run_model_test(model.id, _db())


@pytest.mark.parametrize("mode", ["new", "following", "overridden", "legacy", "manual"])
def test_sync_refreshes_explicit_capabilities_without_overwriting_manual_values(mode) -> None:
    from mato_loop_backend.providers.settings_service import ProviderSettingsService

    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id, model_id="image-model",
        origin=ModelOrigin.MANUAL if mode == "manual" else ModelOrigin.DISCOVERED,
        capabilities={ModelCapability.IMAGE_GENERATION},
        discovery_metadata=(
            {"discovered_capabilities": ["chat" if mode == "overridden" else "image_generation"]}
            if mode != "legacy" else {}
        ),
    )
    settings = AiSettings(providers=[provider], models=[] if mode == "new" else [model])
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [
        DiscoveredModel(id="image-model", capabilities={"image_generation": True}),
    ])
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [
        DiscoveredModel(id="image-model"),
    ])
    discovered = DiscoveredModel(id="image-model", capabilities={
        "image_generation": True, "image_to_image": True, "vision": True,
    })
    for _ in range(2):
        ProviderSettingsService._reconcile_discovered_models(settings, provider, [discovered])
    assert settings.models[0].capabilities == (
        {ModelCapability.IMAGE_GENERATION, ModelCapability.IMAGE_EDITING}
        if mode in {"new", "following"} else {ModelCapability.IMAGE_GENERATION}
    )


async def test_provider_efforts_override_fallback_only_while_advertised(monkeypatch):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible", config={"api_type": "responses"})
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    flags = {"vision": True, "reasoning_efforts": ["low", "future", "max"]}
    defaults = {"enable_thinking": True}
    discover = AsyncMock(return_value=[DiscoveredModel(id="local", capabilities={"vision": True})])
    monkeypatch.setattr(ProviderService, "discover_models", discover)
    await sync_provider_models(provider.id, _db())
    discover.return_value = [DiscoveredModel(id="local", capabilities=flags, sampling_defaults=defaults)]
    await sync_provider_models(provider.id, _db())
    model, = settings.models
    assert model.capabilities == {ModelCapability.CHAT} and model.supports_image_input and model.supports_streaming
    model.reasoning_fallback = provider_routes.ReasoningFallback(efforts=["high"], default="high")
    synced = await sync_provider_models(provider.id, _db())
    assert synced["models"][0]["reasoningEfforts"] == ["low", "max"]
    assert synced["models"][0]["reasoningEffort"] is None
    discover.return_value = [DiscoveredModel(id="local", capabilities={"vision": True}, sampling_defaults=defaults)]
    synced = await sync_provider_models(provider.id, _db())
    assert synced["models"][0]["reasoningEfforts"] == ["high"]
    assert synced["models"][0]["reasoningEffort"] == "high"
    effort = {"supported_levels": ["low", "high", "max"], "default_level": "high"}
    discover.return_value = [DiscoveredModel(id="local", effort=effort, context_window=1_048_576)]
    synced = await sync_provider_models(provider.id, _db())
    updated = synced["models"][0]
    assert (updated["reasoningEfforts"], updated["reasoningEffort"]) == (["low", "high", "max"], "high")
    assert (updated["discoveredContextWindowTokens"], updated["contextWindowTokens"]) == (1_048_576, 128_000)


@pytest.mark.parametrize("metadata,expected", [
    ({"architecture": {"input_modalities": ["text"], "output_modalities": ["decisions"]}}, "decision"),
    ({"output_modalities": ["decisions"]}, "decision"),
    ({"output_modalities": ["text", "decisions"]}, "chat"),
    ({"output_modalities": ["decisions"], "capabilities": {"chat": True}}, "chat"),
    ({"capabilities": {"tts": True}}, "speech_generation"),
    ({"architecture": {"input_modalities": ["text"], "output_modalities": ["audio"]}}, "speech_generation"),
    ({"output_modalities": ["audio", "text"], "input_modalities": ["text"]}, "chat"),
    ({"speech_voices": ["jane"]}, "speech_generation"),
    ({"speech_voices": ["jane"], "capabilities": ["chat"]}, "chat"),
])
def test_sync_recognizes_model_capabilities_without_name_inference(metadata, expected):
    from mato_loop_backend.providers.settings_service import ProviderSettingsService

    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider], models=[])
    discovered = DiscoveredModel(id="generic", **metadata)
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [discovered])
    model, = settings.models
    assert model.capabilities == {expected}
    if "speech_voices" in metadata:
        assert model.discovery_metadata["speech_voices"] == ["jane"]
    if expected == "decision":
        assert model.discovery_metadata["discovered_capabilities"] == ["decision"]
        assert not model.supports_tools and not model.supports_streaming


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("modalities,expected", [
    ({"input_modalities": ["text", "audio", "video"]}, {"text", "audio", "video"}),
    ({"input_modalities": ["text", "pdf"]}, {"text", "pdf"}),
    ({"architecture": {"input_modalities": ["text", "image"]}}, {"text", "image"}),
    ({"input_modalities": ["text"], "architecture": {"input_modalities": ["text", "image"]}}, {"text"}),
])
async def test_sync_retains_discovered_input_modalities_without_name_inference(
    monkeypatch,
    existing,
    modalities,
    expected,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider], models=[ModelConfig(
        provider_id=provider.id, model_id="plain-model", origin=ModelOrigin.DISCOVERED,
    )] if existing else [])
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(
        ProviderService,
        "discover_models",
        AsyncMock(
            return_value=[
                DiscoveredModel(
                    id="plain-model",
                    **modalities,
                ),
                DiscoveredModel(id="video-in-name-only"),
            ]
        ),
    )

    result = await sync_provider_models(provider.id, _db())

    assert settings.models[0].input_modalities == expected
    assert settings.models[1].input_modalities == {ModelInputModality.TEXT}
    assert result["models"][0]["inputModalities"] == sorted(expected)
    assert result["models"][0]["supportsImageInput"] is ("image" in expected)


@pytest.mark.parametrize(
    "limits, expected_maximum, expected_mode, expected_context",
    [
        ({"context_window": 320_000, "max_context_window": 872_000}, 872_000, "recommended", 320_000),
        ({"context_window": 320_000}, None, "recommended", 320_000),
        ({"max_context_window": 872_000}, 872_000, "maximum", 872_000),
        ({}, None, "custom", 128_000),
        ({"context_window": 320_000, "max_context_window": 320_000}, 320_000, "maximum", 320_000),
        ({"context_window": 500_000, "max_context_window": 320_000}, 320_000, "maximum", 320_000),
    ],
)
async def test_codex_sync_adds_discovered_models(
    monkeypatch, limits, expected_maximum, expected_mode, expected_context,
) -> None:
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex")
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json={
        "models": [{
            "slug": "gpt-test",
            "display_name": "GPT Test",
            "visibility": "list",
            **limits,
            "input_modalities": ["text", "image"],
            "default_reasoning_level": "medium",
            "supported_reasoning_levels": [
                {"effort": effort} for effort in ("low", "medium", "high", "xhigh", "max", "ultra")
            ],
        }],
    }))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        codex_oauth.httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    discovered = await codex_oauth.discover_models(access_token="access", account_id=None)
    monkeypatch.setattr(
        ProviderService,
        "discover_models",
        AsyncMock(return_value=discovered),
    )

    result = await sync_provider_models(provider.id, _db())

    model = settings.models[0]
    assert model.model_id == "openai-codex/gpt-test"
    assert model.origin == ModelOrigin.DISCOVERED
    assert model.enabled is False
    assert model.context_window_tokens == expected_context
    assert model.discovered_context_window_tokens == expected_maximum
    assert model.discovery_metadata == discovered[0].metadata
    assert result["models"][0]["contextWindowMode"] == expected_mode
    assert result["models"][0]["recommendedContextWindowTokens"] == limits.get("context_window")
    assert model.supports_parallel_tool_calls is False
    assert model.supports_image_input is True
    assert result["models"][0]["modelId"] == "openai-codex/gpt-test"
    assert result["models"][0]["reasoningEffort"] == "medium"
    assert result["models"][0]["reasoningEfforts"] == [
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
        "ultra",
    ]
    assert settings.models[1].enabled is True
    assert settings.models[1].capabilities == {
        ModelCapability.IMAGE_GENERATION,
        ModelCapability.IMAGE_EDITING,
    }


async def test_sync_maps_manual_codex_alias_to_base_model_and_tier() -> None:
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", pseudonymization_enabled=False)
    model = ModelConfig(provider_id=provider.id, model_id="openai-codex/gpt-6.1-sol-ultrafast")
    settings = AiSettings(providers=[provider], models=[model])
    ProviderSettingsService._reconcile_discovered_models(settings, provider, [DiscoveredModel(
        id=model.model_id, api_model_id="gpt-6.1-sol", service_tier="ultrafast",
    )])

    prepared = await ProviderService.prepare_request(
        provider=provider, model=model, messages=[{"role": "user", "content": "Hi"}], tools=[],
    )

    assert (prepared.request.model, prepared.request.service_tier) == ("gpt-6.1-sol", "ultrafast")


@pytest.mark.parametrize(
    "follow_provider, maximum, expected_mode, expected_context",
    [
        (True, 872_000, "maximum", 872_000),
        (False, 872_000, "custom", 64_000),
        (True, None, "custom", 128_000),
    ],
)
async def test_codex_rediscovery_updates_context_without_replacing_override(
    monkeypatch, follow_provider, maximum, expected_mode, expected_context,
) -> None:
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex")
    model = ModelConfig(
        provider_id=provider.id,
        model_id="openai-codex/gpt-test",
        origin=ModelOrigin.DISCOVERED,
        context_window_tokens=272_000 if follow_provider else 64_000,
        discovered_context_window_tokens=272_000,
        discovery_metadata={"max_model_len": 272_000, "max_context_window": 272_000},
        context_window_mode="maximum" if follow_provider else "custom",
    )
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    discovered = DiscoveredModel(
        id=model.model_id, max_model_len=272_000 if maximum is not None else None,
        max_context_window=maximum,
    )
    monkeypatch.setattr(ProviderService, "discover_models", AsyncMock(return_value=[discovered]))

    result = await sync_provider_models(provider.id, _db())

    assert model.context_window_tokens == expected_context
    assert model.discovered_context_window_tokens == maximum
    assert model.discovery_metadata == discovered.metadata
    assert result["models"][0]["contextWindowMode"] == expected_mode


async def test_lemonade_sync_updates_capabilities_without_replacing_context_override(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(name="Lemonade", adapter_type="lemonade")
    discovered = ModelConfig(
        provider_id=provider.id,
        model_id="media",
        origin=ModelOrigin.DISCOVERED,
        capabilities={ModelCapability.IMAGE_GENERATION},
        context_window_tokens=32_000,
        max_output_tokens=4_000,
    )
    manual = ModelConfig(
        provider_id=provider.id,
        model_id="manual",
        capabilities={ModelCapability.CHAT, ModelCapability.IMAGE_GENERATION},
    )
    settings = AiSettings(providers=[provider], models=[discovered, manual])
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(
        ProviderService,
        "discover_models",
        AsyncMock(
            return_value=[
                DiscoveredModel(
                    id="media",
                    capabilities={ModelCapability.AUDIO_TRANSCRIPTION},
                    max_context_window=8_192,
                    supports_tools=True,
                    supports_parallel_tool_calls=False,
                ),
                DiscoveredModel(id="manual", capabilities={ModelCapability.AUDIO_GENERATION}),
            ]
        ),
    )

    await sync_provider_models(provider.id, _db())

    assert discovered.capabilities == {ModelCapability.AUDIO_TRANSCRIPTION}
    assert discovered.context_window_tokens == 8_192
    assert discovered.discovered_context_window_tokens == 8_192
    assert discovered.context_window_source == "override"
    assert discovered.supports_tools is True
    assert discovered.supports_parallel_tool_calls is False
    assert manual.capabilities == {
        ModelCapability.CHAT,
        ModelCapability.IMAGE_GENERATION,
    }


@pytest.mark.parametrize("context", [8_000, 32_000, 128_000])
async def test_sync_updates_models_following_provider_context(monkeypatch, context) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id,
        model_id="auto-context",
        origin=ModelOrigin.DISCOVERED,
        context_window_tokens=64_000,
        discovered_context_window_tokens=64_000,
        use_discovered_context_window=True,
        max_output_tokens=16_000,
    )
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(
        ProviderService,
        "discover_models",
        AsyncMock(
            return_value=[
                DiscoveredModel(
                    id="auto-context",
                    context_length=context,
                    max_context_window=128_000,
                )
            ]
        ),
    )

    result = await sync_provider_models(provider.id, _db())

    assert model.context_window_tokens == context
    assert model.discovered_context_window_tokens == context
    assert model.max_output_tokens == 16_000
    assert result["models"][0]["contextWindowSource"] == "provider"


async def test_codex_sync_ignores_own_oauth_token_rotation(monkeypatch) -> None:
    credential_id = uuid4()
    credential = SimpleNamespace(
        encrypted_payload=b"old-token",
        metadata_json={"accountId": "account"},
        user_id=None,
    )
    provider = LlmProviderConfig(
        name="Codex",
        adapter_type="openai-codex",
        credential_id=credential_id,
    )
    settings = AiSettings(providers=[provider])
    db = _db()
    db.get.return_value = credential
    _mock_settings(monkeypatch, settings)

    async def discover(_db, **_kwargs):
        credential.encrypted_payload = b"refreshed-token"
        return []

    monkeypatch.setattr(ProviderService, "discover_models", discover)

    await sync_provider_models(provider.id, db)

    assert provider.models_last_synced_at is not None


async def test_codex_login_creates_provider_without_static_model(monkeypatch) -> None:
    saved = LlmProviderConfig(name="Work", adapter_type="openai-codex", credential_id=uuid4())
    draft = LlmProviderConfig(name="Personal", adapter_type="openai-codex")
    attempt = SimpleNamespace(provider_id=None, new_provider=draft)
    device_token = SimpleNamespace(authorization_code="code", code_verifier="verifier")
    credential = SimpleNamespace(id=uuid4())
    settings = AiSettings(providers=[saved])
    db = _db()
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(provider_routes.oauth_manager, "begin_poll", Mock(return_value=(attempt, True)))
    monkeypatch.setattr(provider_routes.oauth_manager, "expired", Mock(return_value=False))
    monkeypatch.setattr(provider_routes.oauth_manager, "end_poll", Mock())
    monkeypatch.setattr(provider_routes.oauth_manager, "finish", Mock())
    monkeypatch.setattr(provider_routes, "poll_device_code", AsyncMock(return_value=device_token))
    monkeypatch.setattr(
        provider_routes,
        "exchange_code",
        AsyncMock(
            return_value={
                "access": "access",
                "refresh": "refresh",
                "expires": 1,
                "account_id": "account",
            }
        ),
    )
    monkeypatch.setattr(provider_routes, "store_credential", AsyncMock(return_value=credential))

    result = await codex_login_status("login", db)

    assert result["status"] == "authenticated"
    assert result["providerId"] == str(draft.id)
    assert [(item.name, item.credential_id) for item in settings.providers] == [
        ("Work", saved.credential_id), ("Personal", credential.id),
    ]
    assert settings.models == []

    db.scalar.return_value = credential
    await codex_logout(draft.id, db)
    assert [item.credential_id for item in settings.providers] == [saved.credential_id, None]


async def test_manual_model_crud_and_toggles(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider])
    db = _db()
    defaults = _mock_settings(monkeypatch, settings)

    await create_manual_model(
        provider.id,
        ModelRequest.model_validate(
            {
                "modelId": "alpha",
                "name": "Alpha",
                "contextWindowTokens": 32_000,
                "maxOutputTokens": 4_000,
                "supportsImageInput": True,
                "reasoningEffort": "low",
            }
        ),
        db,
    )
    model = settings.models[0]
    assert model.origin == ModelOrigin.MANUAL
    assert model.supports_image_input is True
    assert model.reasoning_effort == "low"
    assert defaults.default_model_id is None

    defaults.default_model_id = model.id
    defaults.compaction_model_id = model.id
    defaults.title_generation_model_id = model.id

    await set_model_enabled(model.id, EnabledRequest(enabled=False), db)
    assert model.enabled is False
    assert defaults.default_model_id is None
    assert defaults.compaction_model_id is None
    assert defaults.title_generation_model_id is None

    await set_model_enabled(model.id, EnabledRequest(enabled=True), db)
    await update_model(
        model.id,
        ModelRequest(
            model_id="alpha-v2",
            name="Alpha 2",
            context_window_tokens=64_000,
            max_output_tokens=8_000,
            supports_tools=False,
        ),
        db,
    )
    updated = settings.models[0]
    assert updated.id == model.id
    assert updated.model_id == "alpha-v2"
    assert updated.context_window_tokens == 64_000
    assert updated.supports_parallel_tool_calls is False

    await set_provider_enabled(provider.id, EnabledRequest(enabled=False), db)
    assert defaults.default_model_id is None

    provider.enabled = True
    await delete_model(updated.id, db)
    assert settings.models == []


async def test_instance_model_disable_removes_default_references_for_all_users(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="agent")
    ai = AiSettings(providers=[provider], models=[model])
    profile_id = uuid4()
    instance = ModelDefaultsSettings(default_model_id=model.id, compaction_model_id=model.id, profile_models={profile_id: {"model_id": model.id}})
    user_documents = [
        (uuid4(), UserModelDefaultsSettings(title_generation_model_id=model.id, profile_models={profile_id: {"model_id": model.id}}))
        for _ in range(2)
    ]
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=instance))
    monkeypatch.setattr(
        SettingsStore,
        "list_user_scopes",
        AsyncMock(return_value=[user_id for user_id, _ in user_documents]),
    )
    monkeypatch.setattr(
        SettingsStore,
        "load_optional",
        AsyncMock(
            side_effect=lambda _db, kind, *, user_id=None, **_kwargs: (
                (instance if user_id is None else dict(user_documents)[user_id])
                if kind in {ModelDefaultsSettings, UserModelDefaultsSettings} else None
            )
        ),
    )
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "save", save)
    db = _db()

    await ProviderSettingsService.set_model_enabled(
        db, ai, None, model.id, False
    )

    overrides = [instance, *(document for _, document in user_documents)]
    assert all(
        profile_id not in override.profile_models and not set(override.model_dump(exclude_none=True)) & {
            "default_model_id",
            "compaction_model_id",
            "title_generation_model_id",
        }
        for override in overrides
    )
    assert save.await_count == 4
    db.commit.assert_awaited_once()


async def test_personal_model_delete_cleans_only_owner_defaults(
    monkeypatch,
) -> None:
    owner_id = uuid4()
    provider = LlmProviderConfig(name="Personal", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="personal")
    ai = UserAiSettings(providers=[provider], models=[model])
    instance = ModelDefaultsSettings(default_model_id=model.id)
    personal = UserModelDefaultsSettings(default_model_id=model.id)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=instance))
    load_optional = AsyncMock(side_effect=lambda _db, kind, **_kwargs: personal if kind is UserModelDefaultsSettings else None)
    monkeypatch.setattr(SettingsStore, "load_optional", load_optional)
    list_scopes = AsyncMock()
    monkeypatch.setattr(SettingsStore, "list_user_scopes", list_scopes)
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    db = _db()

    await ProviderSettingsService.delete_model(db, ai, owner_id, model.id)

    assert instance.default_model_id == model.id
    assert personal.default_model_id is None
    load_optional.assert_any_await(
        db, UserModelDefaultsSettings, user_id=owner_id, for_update=True
    )
    list_scopes.assert_not_awaited()
    db.commit.assert_awaited_once()


async def test_model_capability_change_removes_incompatible_default_reference(
    monkeypatch,
) -> None:
    provider = LlmProviderConfig(name="Media", adapter_type="lemonade")
    model = ModelConfig(
        provider_id=provider.id,
        model_id="media",
        capabilities={ModelCapability.IMAGE_GENERATION},
    )
    ai = AiSettings(providers=[provider], models=[model])
    instance = ModelDefaultsSettings(image_generation_model_id=model.id)
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(return_value=instance))
    monkeypatch.setattr(SettingsStore, "list_user_scopes", AsyncMock(return_value=[]))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())

    await ProviderSettingsService.update_model(
        _db(),
        ai,
        None,
        model.id,
        {
            "model_id": model.model_id,
            "capabilities": {ModelCapability.AUDIO_GENERATION},
        },
        None,
    )

    assert instance.image_generation_model_id is None


async def test_voice_catalog_refresh_removes_stale_default(monkeypatch) -> None:
    from mato_loop_backend.providers.settings_service import clear_invalid_model_defaults

    provider = LlmProviderConfig(name="Azure", adapter_type="azure-speech", credential_id=uuid4())
    model = ModelConfig(
        provider_id=provider.id, model_id=azure_speech.SPEECH_MODEL_ID,
        capabilities={ModelCapability.SPEECH_GENERATION},
        discovery_metadata={"speech_voices": [azure_speech.DEFAULT_VOICE]},
    )
    settings = AiSettings(providers=[provider], models=[model], speech_generation_voices={model.id: "removed"})
    defaults = _mock_settings(monkeypatch, settings)
    await clear_invalid_model_defaults(_db(), settings, None, {model.id})
    assert defaults.speech_generation_voices == {}


async def test_duplicate_model_id_is_rejected_per_provider(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(
        providers=[provider],
        models=[ModelConfig(provider_id=provider.id, model_id="exact/id")],
    )
    _mock_settings(monkeypatch, settings)

    with pytest.raises(ApiError) as exc_info:
        await create_manual_model(provider.id, ModelRequest(model_id="exact/id"), _db())

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "provider.modelIdConflict"


async def test_removing_private_override_does_not_expose_history_to_public_session_model(monkeypatch):
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    public = ModelConfig(provider_id=provider.id, model_id="public")
    private = ModelConfig(provider_id=provider.id, model_id="private", trust_level="private")
    settings = AiSettings(providers=[provider], models=[public, private])
    _mock_settings(monkeypatch, settings)
    session = ChatSession(
        agent_profile_id=GENERAL_PROFILE_ID,
        model_config_id=public.id,
        session_profile={"agent_models": {str(GENERAL_PROFILE_ID): {"model_id": str(private.id)}}},
    )
    db = _db()
    db.scalars.return_value.all.return_value = [session]

    await ProviderSettingsService.delete_model(db, settings, None, private.id)

    assert apply_session_ai(settings, session)._model_selection_error == "session.modelSelectionRequired"


@pytest.mark.parametrize("scope", ["instance", "personal"])
@pytest.mark.parametrize("origin", [ModelOrigin.MANUAL, ModelOrigin.DISCOVERED])
async def test_model_delete_clears_defaults_and_sessions_in_its_scope(
    monkeypatch, scope, origin
) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=True)
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="model", origin=origin)
    default_fields = (
        "default_model_id",
        "compaction_model_id",
        "title_generation_model_id",
        "dreaming_model_id",
        "vision_model_id",
        "video_model_id",
        "audio_analysis_model_id",
        "image_generation_model_id",
        "image_editing_model_id",
        "speech_generation_model_id",
        "audio_generation_model_id",
        "audio_transcription_model_id",
    )
    settings_type = AiProviderSettings if scope == "instance" else UserAiSettings
    settings = settings_type(providers=[provider], models=[model])
    defaults = (ModelDefaultsSettings if scope == "instance" else UserModelDefaultsSettings)(**{field: model.id for field in default_fields})
    defaults.dreaming_reasoning_effort = "low"
    instance = settings if scope == "instance" else AiSettings()

    async def load(_db, loaded_type, **_kwargs):
        if loaded_type is AgentProfilesSettings:
            return AgentProfilesSettings()
        return settings if loaded_type is settings_type else instance

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(side_effect=lambda _db, kind, **_kwargs: defaults if isinstance(defaults, kind) else None))
    monkeypatch.setattr(SettingsStore, "list_user_scopes", AsyncMock(return_value=[]))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    db = _db()

    await delete_model(model.id, db, scope=scope, user=user)

    assert settings.models == []
    assert all(getattr(defaults, field) is None for field in default_fields)
    assert defaults.dreaming_reasoning_effort is None


async def test_model_specific_test_uses_selected_model(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    first = ModelConfig(provider_id=provider.id, model_id="first")
    second = ModelConfig(provider_id=provider.id, model_id="second", enabled=False)
    settings = AiSettings(providers=[provider], models=[first, second])
    db = _db()
    _mock_settings(monkeypatch, settings)
    complete = AsyncMock()
    monkeypatch.setattr(ProviderService, "complete", complete)

    assert await run_model_test(second.id, db) == {"status": "ok"}
    assert complete.await_args.kwargs["model"] is second
    assert complete.await_args.kwargs["max_output_tokens"] == 1_024


async def test_model_specific_test_rejects_non_chat_model(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Lemonade", adapter_type="lemonade")
    image = ModelConfig(
        provider_id=provider.id,
        model_id="image",
        capabilities={ModelCapability.IMAGE_GENERATION},
    )
    settings = AiSettings(providers=[provider], models=[image])
    _mock_settings(monkeypatch, settings)

    with pytest.raises(ApiError) as exc_info:
        await run_model_test(image.id, _db())

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "provider.modelCapabilityUnavailable"


async def test_provider_delete_clears_default_without_selecting_another(monkeypatch) -> None:
    first_provider = LlmProviderConfig(name="First", adapter_type="openai-compatible")
    second_provider = LlmProviderConfig(name="Second", adapter_type="openai-compatible")
    first_model = ModelConfig(provider_id=first_provider.id, model_id="first")
    second_model = ModelConfig(provider_id=second_provider.id, model_id="second")
    settings = AiSettings(
        providers=[first_provider, second_provider],
        models=[first_model, second_model],
        default_model_id=first_model.id,
        compaction_model_id=first_model.id,
        title_generation_model_id=first_model.id,
    )
    defaults = _mock_settings(monkeypatch, settings)

    await delete_provider(first_provider.id, _db())

    assert settings.models == [second_model]
    assert defaults.default_model_id is None
    assert defaults.compaction_model_id is None
    assert defaults.title_generation_model_id is None


async def test_instance_provider_mutation_requires_admin(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    monkeypatch.setattr(
        SettingsStore, "load", AsyncMock(return_value=AiSettings(providers=[provider]))
    )
    user = SimpleNamespace(id=uuid4(), is_admin=False)

    with pytest.raises(ApiError) as exc_info:
        await set_provider_enabled(
            provider.id, EnabledRequest(enabled=False), _db(), user=user
        )

    assert exc_info.value.code == "auth.adminRequired"


@pytest.mark.parametrize("allowed", [False, True])
async def test_personal_provider_policy_read_exposes_only_personal_gate(monkeypatch, allowed) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=False)
    access = group_access.FULL_ACCESS.model_copy(update={"personalProviders": allowed})
    monkeypatch.setattr(group_access, "group_access_map", AsyncMock(return_value={user.id: access}))

    assert await get_personal_provider_policy(user, _db()) == {"personalProvidersEnabled": allowed}


@pytest.mark.parametrize("is_admin", [False, True])
async def test_normal_provider_read_is_effective_and_hides_configuration(
    monkeypatch,
    is_admin: bool,
) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=is_admin)
    instance_provider = LlmProviderConfig(
        name="Instance",
        adapter_type="openai-compatible",
        config={"base_url": "https://internal.example/v1"},
    )
    personal_provider = LlmProviderConfig(
        name="Personal",
        adapter_type="openai-compatible",
        config={"base_url": "https://personal.example/v1"},
    )
    models = [
        ModelConfig(provider_id=instance_provider.id, model_id="instance"),
        ModelConfig(provider_id=personal_provider.id, model_id="personal"),
    ]
    effective = AiSettings(
        providers=[instance_provider, personal_provider],
        models=models,
        default_model_id=models[1].id,
    )
    monkeypatch.setattr(
        provider_routes, "load_effective_ai", AsyncMock(return_value=effective)
    )

    result = await list_providers(_db(), user=user)

    assert [item["name"] for item in result["providers"]] == [
        "Instance",
        "Personal",
    ]
    assert "defaultModelId" not in result
    assert all(item["config"] == {} for item in result["providers"])


async def test_owner_can_list_stored_providers_when_personal_creation_is_disabled(monkeypatch) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=False)
    instance_provider = LlmProviderConfig(
        name="Shared", adapter_type="openai-compatible",
        config={"base_url": "https://shared.example/v1"},
    )
    personal_provider = LlmProviderConfig(
        name="Mine", adapter_type="openai-compatible",
        config={"base_url": "https://mine.example/v1"},
    )
    instance = AiSettings(providers=[instance_provider])
    personal = UserAiSettings(providers=[personal_provider])
    access = group_access.FULL_ACCESS.model_copy(update={"personalProviders": False})
    monkeypatch.setattr(group_access, "group_access_map", AsyncMock(return_value={user.id: access}))

    async def load(_db, settings_type, **kwargs):
        if settings_type is UserAiSettings:
            assert kwargs["user_id"] == user.id
            return personal
        return instance

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load))
    monkeypatch.setattr(provider_routes, "load_effective_ai", AsyncMock(return_value=instance))

    result = await list_providers(_db(), scope="personal", user=user)

    assert [item["name"] for item in result["providers"]] == ["Mine"]
    assert result["providers"][0]["config"]["baseUrl"] == "https://mine.example/v1"
    assert result["availableProviders"][0]["config"] == {}
    assert (await list_providers(_db(), user=user))["personalProvidersEnabled"] is False
    with pytest.raises(ApiError, match="provider.personalDisabled"):
        await set_provider_enabled(personal_provider.id, EnabledRequest(enabled=False), _db(), scope="personal", user=user)


async def test_personal_provider_read_includes_effective_selection_catalog(
    monkeypatch,
) -> None:
    db = _db()
    user = SimpleNamespace(id=uuid4(), is_admin=False)
    instance_provider = LlmProviderConfig(
        name="Instance",
        adapter_type="openai-compatible",
        config={"base_url": "https://internal.example/v1"},
    )
    personal_provider = LlmProviderConfig(
        name="Personal",
        adapter_type="openai-compatible",
        config={"base_url": "https://personal.example/v1"},
    )
    instance_model = ModelConfig(provider_id=instance_provider.id, model_id="instance")
    personal_model = ModelConfig(provider_id=personal_provider.id, model_id="personal")
    personal = UserAiSettings(
        providers=[personal_provider],
        models=[personal_model],
        default_model_id=instance_model.id,
    )
    effective = AiSettings(
        providers=[instance_provider, personal_provider],
        models=[instance_model, personal_model],
        default_model_id=instance_model.id,
        title_generation_model_id=instance_model.id,
    )
    monkeypatch.setattr(
        provider_routes, "_load_scoped_ai", AsyncMock(return_value=(personal, user.id))
    )
    load_effective = AsyncMock(return_value=effective)
    monkeypatch.setattr(provider_routes, "load_effective_ai", load_effective)

    result = await list_providers(db, scope="personal", user=user)

    assert [item["name"] for item in result["providers"]] == ["Personal"]
    assert [item["modelId"] for item in result["models"]] == ["personal"]
    assert "defaultModelId" not in result
    assert "effectiveTitleGenerationModelId" not in result
    assert [item["name"] for item in result["availableProviders"]] == [
        "Instance",
        "Personal",
    ]
    assert [item["modelId"] for item in result["availableModels"]] == [
        "instance",
        "personal",
    ]
    assert all(item["config"] == {} for item in result["availableProviders"])
    load_effective.assert_awaited_once_with(db, user.id)


async def test_nonadmin_cannot_read_or_test_explicit_instance_provider(
    monkeypatch,
) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=False)
    load = AsyncMock(return_value=AiSettings())
    complete = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", load)
    monkeypatch.setattr(ProviderService, "complete", complete)

    with pytest.raises(ApiError, match="auth.adminRequired"):
        await list_providers(_db(), scope="instance", user=user)
    with pytest.raises(ApiError, match="auth.adminRequired"):
        await run_model_test(uuid4(), _db(), scope="instance", user=user)
    with pytest.raises(ApiError, match="auth.adminRequired"):
        await codex_logout(uuid4(), _db(), scope="instance", user=user)

    load.assert_not_awaited()
    complete.assert_not_awaited()


@pytest.mark.parametrize("scope", ["instance", "personal"])
async def test_provider_deletion_clears_sessions_and_credentials_in_its_scope(
    monkeypatch, scope
) -> None:
    user = SimpleNamespace(id=uuid4(), is_admin=True)
    provider = LlmProviderConfig(
        name="Scoped",
        adapter_type="openai-compatible",
        credential_id=uuid4(),
    )
    model = ModelConfig(provider_id=provider.id, model_id="model")
    instance = AiSettings(providers=[provider], models=[model])
    personal = UserAiSettings(providers=[provider], models=[model])

    async def load(_db, settings_type, **_kwargs):
        if settings_type is AgentProfilesSettings:
            return AgentProfilesSettings()
        return personal if settings_type is UserAiSettings else instance

    delete_credential = AsyncMock(return_value=True)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(side_effect=load))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(return_value=None))
    monkeypatch.setattr(SettingsStore, "list_user_scopes", AsyncMock(return_value=[]))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    monkeypatch.setattr(provider_routes, "delete_credential", delete_credential)
    db = _db()

    await delete_provider(provider.id, db, scope=scope, user=user)

    delete_credential.assert_awaited_once_with(
        db, provider.credential_id, owner_id=user.id if scope == "personal" else None
    )


def test_lemonade_nemochonk_reasoning_without_advertised_levels() -> None:
    provider = LlmProviderConfig(name="Lemonade", adapter_type="lemonade")
    model = ModelConfig(provider_id=provider.id, model_id="NemoChonk-Nano-95B-A7B-Preview-Loom")
    item = _settings_payload(AiSettings(providers=[provider], models=[model]))["models"][0]
    assert (item["reasoningEfforts"], item["reasoningEffort"]) == (["low", "high", "max"], "high")


def test_provider_payload_contains_discovery_fields_in_camel_case() -> None:
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        trust_level="private",
    )
    model = ModelConfig.model_validate(
        {
            "provider_id": provider.id,
            "model_id": "Qwen/Qwen3.8-27B",
            "supportsImageInput": True,
        }
    )

    payload = _settings_payload(AiSettings(providers=[provider], models=[model]))

    assert payload["providers"][0]["modelsLastSyncedAt"] is None
    assert payload["providers"][0]["trustLevel"] == "private"
    assert payload["providers"][0]["pseudonymizationEnabled"] is True
    assert payload["models"][0]["origin"] == "manual"
    assert payload["models"][0]["availability"] == "available"
    assert payload["models"][0]["lastSeenAt"] is None
    assert payload["models"][0]["discoveryMetadata"] == {}
    assert payload["models"][0]["supportsImageInput"] is True
    assert payload["models"][0]["trustLevel"] is None
    assert payload["models"][0]["effectiveTrustLevel"] == "private"
    assert payload["models"][0]["pseudonymizationEnabled"] is None
    assert payload["models"][0]["effectivePseudonymizationEnabled"] is True
    assert payload["models"][0]["reasoningEffort"] == "medium"
    assert payload["models"][0]["reasoningEfforts"] == [
        "none",
        "low",
        "medium",
        "xhigh",
    ]
    assert "compactionModelId" not in payload
    assert "titleGenerationModelId" not in payload
    assert "titleVisionFallbackEnabled" not in payload


@pytest.mark.parametrize("value", [0, -1, True, 1.5, 2.0, "512"])
def test_model_request_rejects_invalid_output_limits(value) -> None:
    with pytest.raises(ValidationError):
        ModelRequest(modelId="opaque", maxOutputTokens=value)


@pytest.mark.parametrize("key", ["context_window_tokens", "contextWindowTokens"])
@pytest.mark.parametrize("output", [None, 1])
def test_model_request_requires_two_context_tokens_with_auto_or_minimum_cap(key, output) -> None:
    with pytest.raises(ValidationError):
        ModelRequest(modelId="opaque", maxOutputTokens=output, **{key: 1})
    request = ModelRequest(modelId="opaque", maxOutputTokens=output, **{key: 2})
    assert request.context_window_tokens == 2
    assert request.max_output_tokens == output


@pytest.mark.parametrize("field", ["discoveredMaxOutputTokens", "discovered_max_output_tokens"])
def test_discovered_output_limit_is_read_only(field) -> None:
    with pytest.raises(ValidationError):
        ModelRequest(modelId="opaque", **{field: 512})


async def test_legacy_speech_model_can_be_updated_without_retired_setting(monkeypatch):
    provider = LlmProviderConfig(name='TTS', adapter_type='openai-compatible')
    model = ModelConfig.model_validate(dict(provider_id=provider.id, model_id='speech',
                                           capabilities=['speech_generation'], speech_normalization='user_language'))
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    result = await update_model(model.id, ModelRequest(modelId='speech', name='Stimme'), _db())
    assert 'speechNormalization' not in result['models'][0]
    assert 'speech_normalization' not in settings.models[0].model_dump()


async def test_model_output_update_preserves_omitted_fields_and_explicit_auto(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    db = _db()
    result = await create_manual_model(provider.id, ModelRequest(modelId="opaque"), db)
    assert result["models"][0]["maxOutputTokens"] is None
    assert result["models"][0]["discoveredMaxOutputTokens"] is None
    model = settings.models[0]
    model.max_output_tokens = 64_000
    model.discovered_max_output_tokens = 8_192
    model.reasoning_effort = ReasoningEffort.HIGH
    model.reasoning_summary = True
    model.config = {"maxOutputTokens": 512, "temperature": 0.7, "unknown": {"x": [1]}}
    before = model.model_dump()
    for context in (4_096, 128_000):
        result = await update_model(
            model.id, ModelRequest(modelId="opaque", contextWindowTokens=context), db,
        )
        assert settings.models[0].model_dump() == {**before, "context_window_tokens": context}
        assert result["models"][0]["maxOutputTokens"] == 64_000
        assert result["models"][0]["discoveredMaxOutputTokens"] == 8_192
    result = await update_model(model.id, ModelRequest(modelId="opaque", maxOutputTokens=None), db)
    assert result["models"][0]["maxOutputTokens"] is None
    assert settings.models[0].config == before["config"]
    assert ModelConfig.model_validate(settings.models[0].model_dump()).max_output_tokens is None


@pytest.mark.parametrize("cap", [None, 32_768, 0, -1, True, 2.0, "32768"])
async def test_discovery_trusts_only_documented_output_cap_metadata(monkeypatch, cap) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    settings = AiSettings(providers=[provider])
    _mock_settings(monkeypatch, settings)
    discovered = DiscoveredModel(
        id="opaque", context_length=128_000, max_tokens=512, max_output_tokens=1_024,
        default_parameters={"max_tokens": 256},
        top_provider={"max_completion_tokens": cap, "unknown": "not exposed"},
    )
    monkeypatch.setattr(ProviderService, "discover_models", AsyncMock(return_value=[discovered]))
    result = await sync_provider_models(provider.id, _db())
    expected = cap if type(cap) is int and cap > 0 else None
    assert result["models"][0]["maxOutputTokens"] is None
    assert result["models"][0]["discoveredMaxOutputTokens"] == expected
    assert discovered.metadata.get("top_provider") == (
        {"max_completion_tokens": expected} if expected else None
    )
    settings.models[0].max_output_tokens = 100_000
    monkeypatch.setattr(ProviderService, "discover_models", AsyncMock(return_value=[DiscoveredModel(id="opaque")]))
    result = await sync_provider_models(provider.id, _db())
    assert result["models"][0]["discoveredMaxOutputTokens"] is None
    assert result["models"][0]["maxOutputTokens"] == 100_000


@pytest.mark.parametrize("manual_cap", [None, 64_000])
async def test_sync_applies_manual_model_provider_limits_without_overwriting_other_settings(
    monkeypatch, manual_cap,
) -> None:
    provider = LlmProviderConfig(name="OpenRouter", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id, model_id="exact/id", name="Manual", enabled=False,
        context_window_tokens=8_192, max_output_tokens=manual_cap,
        reasoning_effort=ReasoningEffort.HIGH,
        config={"temperature": 0.7, "unknown": [1, None]},
    )
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    before = model.model_dump()
    for cap in (32_768, None):
        discovered = DiscoveredModel(
            id=model.model_id, name="Discovered", context_length=4_096,
            capabilities={ModelCapability.IMAGE_GENERATION},
            capabilities_authoritative=True, supports_tools=False,
            **({"top_provider": {"max_completion_tokens": cap}} if cap else {}),
        )
        monkeypatch.setattr(ProviderService, "discover_models", AsyncMock(return_value=[discovered]))
        result = await sync_provider_models(provider.id, _db())
        assert model.model_dump() == {
            **before, "discovered_max_output_tokens": cap,
            "discovered_context_window_tokens": 4_096, "context_window_tokens": 4_096,
        }
        assert result["models"][0]["discoveredMaxOutputTokens"] == cap
        assert result["models"][0]["maxOutputTokens"] == manual_cap


async def test_model_rename_clears_discovered_request_metadata(monkeypatch) -> None:
    provider = LlmProviderConfig(name="Local", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id, model_id="A", discovered_max_output_tokens=512,
        max_output_tokens=64_000, context_window_tokens=8_192,
        config={"temperature": 0.7}, reasoning_effort=ReasoningEffort.HIGH,
        discovery_metadata={"api_model_id": "A", "service_tier": "ultrafast", "name": "Kept"},
    )
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    before = model.model_dump()
    await update_model(model.id, ModelRequest(modelId="B"), _db())
    assert settings.models[0].model_dump() == {
        **before, "model_id": "B", "discovered_max_output_tokens": None,
        "discovery_metadata": {"name": "Kept"},
    }


@pytest.mark.parametrize("origin", list(ModelOrigin))
@pytest.mark.parametrize("switch", [False, True])
async def test_model_provider_binding_changes_clear_only_discovered_cap(monkeypatch, origin, switch) -> None:
    providers = [LlmProviderConfig(name=name, adapter_type="openai-compatible") for name in ("A", "B")]
    model = ModelConfig(
        provider_id=providers[0].id, model_id="same-id", origin=origin,
        discovered_max_output_tokens=512, max_output_tokens=64_000,
        context_window_tokens=8_192, config={"temperature": 0.7},
    )
    settings = AiSettings(providers=providers, models=[model])
    _mock_settings(monkeypatch, settings)
    before = model.model_dump()
    target = providers[int(switch)].id
    await ProviderSettingsService.update_model(
        _db(), settings, None, model.id,
        {"model_id": model.model_id, "provider_id": str(target)}, None,
    )
    assert settings.models[0].model_dump() == {
        **before, "provider_id": target,
        "discovered_max_output_tokens": None if switch else 512,
    }


@pytest.mark.parametrize("origin", list(ModelOrigin))
@pytest.mark.parametrize("change", ["endpoint", "api_type", "api_key", "remove_api_key", "none"])
async def test_provider_identity_updates_invalidate_caps_in_both_origins(monkeypatch, origin, change) -> None:
    provider = LlmProviderConfig(
        name="Local", adapter_type="openai-compatible", credential_id=uuid4(),
        config={"base_url": "https://provider.test/v1", "api_type": "chat_completions"},
    )
    other = LlmProviderConfig(name="Other", adapter_type="openai-compatible")
    model = ModelConfig(
        provider_id=provider.id, model_id="not-listed", origin=origin,
        discovered_max_output_tokens=512, max_output_tokens=64_000,
        context_window_tokens=8_192, config={"temperature": 0.7},
    )
    untouched = ModelConfig(provider_id=other.id, model_id=model.model_id, discovered_max_output_tokens=256)
    settings = AiSettings(providers=[provider, other], models=[model, untouched])
    _mock_settings(monkeypatch, settings)
    monkeypatch.setattr(provider_routes, "load_credential", AsyncMock(return_value=None))
    monkeypatch.setattr(provider_routes, "store_credential", AsyncMock(return_value=SimpleNamespace(id=uuid4())))
    monkeypatch.setattr(provider_routes, "delete_credential", AsyncMock(return_value=True))
    before = model.model_dump()
    await update_openai_provider(provider.id, OpenAIProviderRequest(
        name="Renamed",
        base_url="https://other.test/v1" if change == "endpoint" else provider.config["base_url"],
        api_type="responses" if change == "api_type" else "chat_completions",
        api_key="test-key" if change == "api_key" else None,
        remove_api_key=change == "remove_api_key",
    ), _db())
    assert model.model_dump() == {
        **before, "discovered_max_output_tokens": 512 if change == "none" else None,
        "availability": ModelAvailability.MISSING
        if origin == ModelOrigin.DISCOVERED and change != "none" else before["availability"],
    }
    assert untouched.discovered_max_output_tokens == 256
    monkeypatch.setattr(ProviderService, "discover_models", AsyncMock(return_value=[]))
    await sync_provider_models(provider.id, _db())
    if origin == ModelOrigin.DISCOVERED:
        assert model not in settings.models
    else:
        assert model.discovered_max_output_tokens is None
        assert model.enabled is True
        assert model.availability == ModelAvailability.AVAILABLE
        assert model.max_output_tokens == 64_000
    assert untouched.discovered_max_output_tokens == 256


@pytest.mark.parametrize("change", ["account", "credential", "none"])
async def test_codex_identity_change_clears_caps_but_token_rotation_preserves_them(monkeypatch, change) -> None:
    credential = SimpleNamespace(id=uuid4(), metadata_json={"accountId": "old"})
    provider = LlmProviderConfig(name="Codex", adapter_type="openai-codex", credential_id=credential.id)
    model = ModelConfig(provider_id=provider.id, model_id="opaque", discovered_max_output_tokens=512)
    settings = AiSettings(providers=[provider], models=[model])
    _mock_settings(monkeypatch, settings)
    db = _db()
    db.scalar.return_value = credential
    before = model.model_dump()
    messages = [{"role": "user", "content": "Start"}]
    options = dict(provider=provider, model=model, tools=[], pseudonymization_enabled=False)
    first = await ProviderService.prepare_request(messages=messages, **options)
    messages.append({"role": "assistant", "content": "Answer", "provider_data": {
        "continuation_scope": first.request.continuation_scope,
        "responses_output_items": [{"type": "reasoning", "encrypted_content": "old-reasoning"}],
    }})

    async def store(_db, *, credential, **_values):
        return (credential if change != "credential" else None) or SimpleNamespace(id=uuid4())

    await ProviderSettingsService.connect_codex(
        db, settings, {"account_id": "new" if change == "account" else "old"}, None,
        provider_id=provider.id, new_provider=None,
        store_credential=store,
    )
    replay = await ProviderService.prepare_request(messages=messages, **options)
    assert ("old-reasoning" in str(_responses_body(replay.request)["input"])) is (change == "none")
    if change == "account":
        db.delete.assert_awaited_once_with(credential)
    assert model.model_dump() == {**before, "discovered_max_output_tokens": 512 if change == "none" else None}
    model.discovered_max_output_tokens = 512
    await ProviderSettingsService.disconnect_codex(
        db, settings, None, provider.id,
    )
    assert model.model_dump() == {**before, "discovered_max_output_tokens": None}

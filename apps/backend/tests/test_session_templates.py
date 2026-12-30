import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import group_access
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes.model_defaults import get_defaults, save_defaults
from mato_loop_backend.api.routes.session_templates import (
    delete_template,
    list_templates,
    save_template,
)
from mato_loop_backend.api.routes.sessions import SessionOptionsRequest, session_defaults
from mato_loop_backend.models import ChatSession, Project, UserAccount
from mato_loop_backend.providers import azure_speech
from mato_loop_backend.providers.codex.oauth import CODEX_IMAGE_MODEL_ID
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.sessions.templates import load_template
from mato_loop_backend.settings import SettingsStore, load_effective_ai
from mato_loop_backend.settings.effective import (
    apply_session_ai,
    initialize_subagent_default,
    session_agent_allowed,
    session_model_trust,
)
from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    GENERAL_PROFILE_ID,
    INTERACTIVE_PROFILE_ID,
    PLAN_PROFILE_ID,
    SYSADMIN_PROFILE_ID,
    AiProviderSettings,
    AiSettings,
    GeneralSettings,
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelDefaults,
    ModelDefaultsSettings,
    TrustLevel,
    UserAiSettings,
    UserModelDefaultsSettings,
)
from mato_loop_backend.settings.session_profiles import (
    CODING_TEMPLATE_ID,
    DEFAULT_TEMPLATE_ID,
    ChatModelOverride,
    SessionProfileSnapshot,
    SessionTemplate,
    SessionTemplatesSettings,
    UserSessionTemplatesSettings,
)

pytestmark = pytest.mark.usefixtures("no_active_voice")


@pytest.fixture
def documents(monkeypatch):
    values = {}
    async def load(_db, model, *, user_id=None, **_kwargs):
        return values.get((model, user_id), model()).model_copy(deep=True)
    async def optional(_db, model, *, user_id=None, **_kwargs):
        return await load(_db, model, user_id=user_id) if (model, user_id) in values else None
    async def save(_db, value, *, user_id=None):
        values[type(value), user_id] = value.model_copy(deep=True)
    monkeypatch.setattr(SettingsStore, "load", load)
    monkeypatch.setattr(SettingsStore, "load_optional", optional)
    monkeypatch.setattr(SettingsStore, "save", save)
    return values


async def test_template_copy_and_agent_model_resolution(documents):
    user_id = uuid4()
    global_model, personal_model, session_model, plan_model = (uuid4() for _ in range(4))
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[ModelConfig(id=model_id, provider_id=provider.id, model_id=str(model_id)) for model_id in (global_model, personal_model, session_model, plan_model)])
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(default_model_id=global_model, title_generation_model_id=global_model, reasoning_effort="low")
    documents[UserModelDefaultsSettings, user_id] = UserModelDefaultsSettings(default_model_id=personal_model)
    template = await load_template(AsyncMock(), user_id, CODING_TEMPLATE_ID)
    template.model_id = session_model
    template.agent_models[PLAN_PROFILE_ID] = ChatModelOverride(model_id=plan_model, reasoning_effort="high")
    snapshot = template.snapshot()
    session = ChatSession(agent_profile_id=PLAN_PROFILE_ID, model_config_id=template.model_id, session_profile=snapshot.model_dump(mode="json"))
    template.agent_ids.append(SYSADMIN_PROFILE_ID)
    ai = await load_effective_ai(AsyncMock(), user_id)
    plan = apply_session_ai(ai, session)
    build = apply_session_ai(ai, session, BUILD_PROFILE_ID)
    assert (ai.default_model_id, plan.default_model_id, plan.reasoning_effort, build.default_model_id, plan.title_generation_model_id, session_agent_allowed(session, SYSADMIN_PROFILE_ID)) == (personal_model, plan_model, "high", session_model, global_model, False)

    documents[GeneralSettings, None] = GeneralSettings(blockPublicChatInPrivateSessions=True)
    session.trust_level = "private"
    restricted = apply_session_ai(await load_effective_ai(AsyncMock(), user_id), session)
    assert (restricted.default_model_id, restricted._model_selection_error, restricted.title_generation_model_id) == (
        None, "session.privateModelRequired", global_model,
    )

    # A private per-profile override must also block the public session default on a profile switch.
    session.trust_level = "public"
    ai = await load_effective_ai(AsyncMock(), user_id)
    next(model for model in ai.models if model.id == plan_model).trust_level = TrustLevel.PRIVATE
    switched = apply_session_ai(ai, session, BUILD_PROFILE_ID, previous=session_model_trust(ai, session))
    assert (switched.default_model_id, switched._model_selection_error) == (None, "session.privateModelRequired")


@pytest.mark.parametrize("session_model", [False, True])
async def test_profile_defaults_inherit_independently_below_session_choices(documents, session_model):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=True)
    db = AsyncMock(spec=AsyncSession)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    models = [ModelConfig(provider_id=provider.id, model_id=name, discovery_metadata={"reasoning_efforts": ["low", "high"], "default_reasoning_effort": "low"}) for name in ("default", "profile", "personal", "session")]
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=models)
    await save_defaults(ModelDefaults(default_model_id=models[0].id, title_generation_model_id=models[0].id, dreaming_model_id=models[1].id, dreaming_reasoning_effort="low", profile_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=models[1].id, reasoning_effort="low")}), user, db, "instance")
    await save_defaults(ModelDefaults(default_model_id=models[2].id, dreaming_reasoning_effort="high", profile_models={PLAN_PROFILE_ID: ChatModelOverride(reasoning_effort="high")}), user, db, "personal")
    ai = await load_effective_ai(db, user.id)
    assert (ai.dreaming_model_id, ai.dreaming_reasoning_effort) == (models[1].id, "high")
    session = ChatSession(agent_profile_id=PLAN_PROFILE_ID, model_config_id=models[3].id if session_model else None)
    selected = apply_session_ai(ai, session)
    other = apply_session_ai(ai, session, BUILD_PROFILE_ID)
    assert (selected.default_model_id, selected.reasoning_effort, other.default_model_id, selected.title_generation_model_id) == (models[3 if session_model else 1].id, "high", models[3 if session_model else 2].id, models[0].id)


@pytest.mark.parametrize("existing, expected", [(True, "active"), (False, "session")])
async def test_subagent_inheritance_initialized_only_once(documents, existing, expected):
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = uuid4() if existing else None
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(subagent_model_id=None)
    await initialize_subagent_default(db)
    db.scalar.return_value = uuid4()
    await initialize_subagent_default(db)
    assert (await load_effective_ai(db, uuid4())).subagent_inheritance == expected


async def test_subagent_default_allows_personal_adaptive_and_inherits_on_reset(documents):
    user = UserAccount(id=uuid4(), is_admin=True)
    db = AsyncMock(spec=AsyncSession)
    shared = LlmProviderConfig(name="Shared", adapter_type="openai-compatible")
    chat = ModelConfig(provider_id=shared.id, model_id="chat")
    documents[AiProviderSettings, None] = AiProviderSettings(
        providers=[shared], models=[chat],
    )
    personal = LlmProviderConfig(
        name="Personal", adapter_type="adaptive", config={"classifier": {"model_id": str(chat.id)}},
    )
    adaptive = ModelConfig(
        provider_id=personal.id, model_id="adaptive",
        config={tier: {"model_id": str(chat.id)} for tier in ("fast", "thorough", "expert")},
    )
    documents[UserAiSettings, user.id] = UserAiSettings(providers=[personal], models=[adaptive])
    await save_defaults(ModelDefaults(subagent_model_id=chat.id), user, db, "instance")
    inherited = await save_defaults(ModelDefaults(subagentInheritance="session"), user, db, "personal")
    assert inherited["effective"]["subagentModelId"] is None and inherited["effective"]["subagentInheritance"] == "session"
    selected = await save_defaults(ModelDefaults(subagentModelId=adaptive.id), user, db, "personal")
    reset = await save_defaults(ModelDefaults(subagent_model_id=None), user, db, "personal")
    assert (selected["effective"]["subagentModelId"], reset["effective"]["subagentModelId"]) == (
        str(adaptive.id), str(chat.id),
    )
    await save_defaults(ModelDefaults(subagent_inheritance="active"), user, db, "instance")
    selected = await save_defaults(ModelDefaults(subagentModelId=adaptive.id), user, db, "personal")
    assert selected["effective"]["subagentInheritance"] is None


async def test_subagent_default_rejects_chat_without_tools(documents):
    provider = LlmProviderConfig(name="Shared", adapter_type="openai-compatible")
    chat = ModelConfig(provider_id=provider.id, model_id="chat", supports_tools=False)
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[chat])
    with pytest.raises(ApiError, match="provider.modelCapabilityUnavailable") as error:
        await save_defaults(
            ModelDefaults(subagent_model_id=chat.id), UserAccount(id=uuid4()), AsyncMock(spec=AsyncSession), "personal",
        )
    assert error.value.field == "subagentModelId"


async def test_image_editing_default_inherits_instance_override_and_validates_capability(documents):
    user = UserAccount(id=uuid4(), is_admin=True)
    db = AsyncMock(spec=AsyncSession)
    images = LlmProviderConfig(name="Images", adapter_type="lemonade")
    edits = LlmProviderConfig(name="Edits", adapter_type="openai-codex", credential_id=uuid4())
    shared = ModelConfig(provider_id=images.id, model_id="images", capabilities={ModelCapability.IMAGE_GENERATION})
    editing = ModelConfig(provider_id=edits.id, model_id=CODEX_IMAGE_MODEL_ID, capabilities={ModelCapability.IMAGE_EDITING})
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[images, edits], models=[shared, editing])
    await save_defaults(ModelDefaults(image_editing_model_id=editing.id), user, db, "instance")
    await save_defaults(ModelDefaults(image_generation_model_id=shared.id), user, db, "personal")

    effective = await load_effective_ai(db, user.id)

    assert (effective.image_generation_model_id, effective.image_editing_model_id) == (shared.id, editing.id)
    with pytest.raises(ApiError, match="provider.modelCapabilityUnavailable"):
        await save_defaults(ModelDefaults(image_editing_model_id=shared.id), user, db, "personal")


async def test_speech_voice_defaults_inherit_per_model_and_reset_to_global(documents):
    user = UserAccount(id=uuid4(), is_admin=True)
    db = AsyncMock(spec=AsyncSession)
    providers = [LlmProviderConfig(name=name, adapter_type="azure-speech", credential_id=uuid4()) for name in ("First", "Second")]
    models = [ModelConfig(
        provider_id=provider.id, model_id=azure_speech.SPEECH_MODEL_ID,
        capabilities={ModelCapability.SPEECH_GENERATION},
        discovery_metadata={"speech_voices": ["de-DE-KatjaNeural", azure_speech.DEFAULT_VOICE]},
    ) for provider in providers]
    documents[AiProviderSettings, None] = AiProviderSettings(providers=providers, models=models)
    global_voices = {model.id: azure_speech.DEFAULT_VOICE for model in models}
    await save_defaults(ModelDefaults(speech_generation_voices=global_voices), user, db, "instance")
    await save_defaults(ModelDefaults(speech_generation_voices={models[0].id: "de-DE-KatjaNeural"}), user, db, "personal")
    selected = (await load_effective_ai(db, user.id)).speech_generation_voices
    await save_defaults(ModelDefaults(speech_generation_voices={}), user, db, "personal")
    reset = (await get_defaults(user, db, "personal"))["effective"]["speechGenerationVoices"]
    assert (selected, reset) == (
        {models[0].id: "de-DE-KatjaNeural", models[1].id: azure_speech.DEFAULT_VOICE},
        {str(key): value for key, value in global_voices.items()},
    )


@pytest.mark.parametrize("invalid", ["voice", "foreign_model"])
async def test_speech_voice_defaults_validate_discovered_model_and_voice(documents, invalid):
    user = UserAccount(id=uuid4(), is_admin=True)
    provider = LlmProviderConfig(name="Azure", adapter_type="azure-speech", credential_id=uuid4())
    model = ModelConfig(
        provider_id=provider.id, model_id=azure_speech.SPEECH_MODEL_ID,
        capabilities={ModelCapability.SPEECH_GENERATION},
        discovery_metadata={"speech_voices": [azure_speech.DEFAULT_VOICE]},
    )
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[model])
    with pytest.raises(ApiError) as error:
        await save_defaults(ModelDefaults(speech_generation_voices={
            uuid4() if invalid == "foreign_model" else model.id: "unknown" if invalid == "voice" else azure_speech.DEFAULT_VOICE,
        }), user, AsyncMock(spec=AsyncSession), "personal")
    assert (error.value.code, error.value.field) == (
        "validation.invalidChoice" if invalid == "voice" else "provider.modelCapabilityUnavailable",
        "speechGenerationVoices",
    )


async def test_profile_model_uses_its_default_when_inherited_reasoning_is_unsupported(documents):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=True)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    models = [ModelConfig(provider_id=provider.id, model_id=name, discovery_metadata={"reasoning_efforts": [effort], "default_reasoning_effort": effort}) for name, effort in (("standard", "low"), ("profile", "high"))]
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=models)
    await save_defaults(ModelDefaults(default_model_id=models[0].id, reasoning_effort="low", profile_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=models[1].id)}), user, AsyncMock(spec=AsyncSession), "instance")
    selected = apply_session_ai(await load_effective_ai(AsyncMock(spec=AsyncSession), user.id), ChatSession(agent_profile_id=PLAN_PROFILE_ID))
    assert (selected.default_model_id, selected.reasoning_effort) == (models[1].id, None)


def test_kimi_responses_preserves_supported_inherited_reasoning():
    provider = LlmProviderConfig(name="Kimi Code", adapter_type="openai-compatible", config={"api_type": "responses"})
    model = ModelConfig(provider_id=provider.id, model_id="kimi-for-coding")
    settings = AiSettings(providers=[provider], models=[model], default_model_id=model.id, reasoning_effort="low")
    assert apply_session_ai(settings, ChatSession()).reasoning_effort == "low"


@pytest.mark.parametrize("include_choices", [False, True])
async def test_standard_model_change_revalidates_preserved_profile_reasoning(documents, include_choices):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=True)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    models = [ModelConfig(provider_id=provider.id, model_id=effort, discovery_metadata={"reasoning_efforts": [effort], "default_reasoning_effort": effort}) for effort in ("high", "low")]
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=models)
    choices = {PLAN_PROFILE_ID: ChatModelOverride(reasoning_effort="high")}
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(default_model_id=models[0].id, profile_models=choices)
    payload = ModelDefaults(default_model_id=models[1].id, **({"profile_models": choices} if include_choices else {}))
    with pytest.raises(ApiError, match="validation.invalidChoice"):
        await save_defaults(payload, user, AsyncMock(spec=AsyncSession), "instance")


@pytest.mark.parametrize("unavailable", ["missing", "providers_disabled"])
async def test_unavailable_personal_profile_model_inherits_valid_default(documents, unavailable, default_group_for_unit_doubles):
    default_group_for_unit_doubles(personalProviders=unavailable != "providers_disabled")
    user_id = uuid4()
    provider = LlmProviderConfig(name="Global", adapter_type="openai-compatible")
    standard, profile = [ModelConfig(provider_id=provider.id, model_id=name) for name in ("standard", "profile")]
    personal_provider = LlmProviderConfig(name="Personal", adapter_type="openai-compatible")
    personal = ModelConfig(provider_id=personal_provider.id, model_id="personal", availability="missing" if unavailable == "missing" else "available")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[standard, profile])
    documents[UserAiSettings, user_id] = UserAiSettings(providers=[personal_provider], models=[personal])
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(default_model_id=standard.id, profile_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=profile.id)})
    documents[UserModelDefaultsSettings, user_id] = UserModelDefaultsSettings(profile_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=personal.id)})
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = UserAccount(id=user_id, is_admin=False)
    ai = await load_effective_ai(db, user_id)
    fresh = apply_session_ai(ai, ChatSession(agent_profile_id=PLAN_PROFILE_ID))
    private = apply_session_ai(ai, ChatSession(agent_profile_id=PLAN_PROFILE_ID, trust_level="private"))
    assert (fresh.default_model_id, private.default_model_id, private._model_selection_error) == (
        profile.id, None, "session.modelSelectionRequired",
    )


@pytest.mark.parametrize("invalid", ["profile", "model", "tools", "reasoning"])
async def test_profile_defaults_validate_profile_and_chat_model(documents, invalid):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=True)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="chat", supports_tools=invalid != "tools")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[model])
    choice = ChatModelOverride(model_id=uuid4() if invalid == "model" else model.id, reasoning_effort="high" if invalid == "reasoning" else None)
    with pytest.raises(ApiError, match={"profile": "agentProfile.selectedUnavailable", "model": "session.modelUnavailable", "tools": "session.modelUnavailable", "reasoning": "validation.invalidChoice"}[invalid]):
        await save_defaults(ModelDefaults(profile_models={uuid4() if invalid == "profile" else PLAN_PROFILE_ID: choice}), user, AsyncMock(spec=AsyncSession), "instance")


@pytest.mark.parametrize("scope", ["instance", "personal"])
async def test_dreaming_defaults_reject_unsupported_reasoning(documents, scope):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=True)
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="qwen3.8-27b")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[model])
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(dreaming_model_id=model.id)
    with pytest.raises(ApiError) as error:
        await save_defaults(ModelDefaults(dreaming_model_id=model.id, dreaming_reasoning_effort="ultra"), user, AsyncMock(spec=AsyncSession), scope)
    assert (error.value.code, error.value.field) == ("validation.invalidChoice", "dreamingReasoningEffort")


async def test_preview_resolves_the_current_draft_not_the_original_template(documents):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash")
    model_id = uuid4()
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[ModelConfig(id=model_id, provider_id=provider.id, model_id="chat")])
    payload = SessionOptionsRequest(session_template_id=CODING_TEMPLATE_ID, agent_profile_id=PLAN_PROFILE_ID, memory_mode="read_only", session_profile=SessionProfileSnapshot(agent_ids=[PLAN_PROFILE_ID, BUILD_PROFILE_ID], agent_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=model_id, reasoning_effort="high")}))
    result = await session_defaults(user, AsyncMock(spec=AsyncSession), payload)
    assert (result["effectiveModelId"], result["effectiveReasoningEffort"], result["memoryMode"]) == (str(model_id), "high", "read_only")


@pytest.mark.parametrize("explicit", [None, DEFAULT_TEMPLATE_ID])
async def test_preview_inherits_project_template_unless_explicit(documents, explicit):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash")
    project = Project(id=uuid4(), user_id=user.id, default_session_template_id=CODING_TEMPLATE_ID, git_workspace_mode="worktree")
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = project
    result = await session_defaults(user, db, SessionOptionsRequest(project_id=project.id, session_template_id=explicit))
    assert (result["sessionTemplateId"], result["workspaceMode"]) == (str(explicit or CODING_TEMPLATE_ID), "local" if explicit else "worktree")
    assert result["sessionProfile"]["keyboardAgentIds"] == (None if explicit else [str(PLAN_PROFILE_ID), str(BUILD_PROFILE_ID)])


@pytest.mark.parametrize("explicit", [False, True])
async def test_agent_model_requires_configured_selection(documents, explicit):
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    models = [ModelConfig(provider_id=provider.id, model_id=name, **options) for name, options in [
        ("disabled", {"enabled": False}), ("plain-chat", {"supports_tools": False}),
        ("first", {}), ("second", {}),
    ]]
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=models)
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(default_model_id=models[0].id if explicit else None)
    effective = await load_effective_ai(AsyncMock(spec=AsyncSession), uuid4())
    assert effective.default_model_id is None


@pytest.mark.parametrize("scope,allowed,admin,available", [
    ("instance", True, True, False), ("personal", True, False, True),
    ("personal", False, False, False), ("personal", False, True, True),
])
async def test_automatic_model_display_respects_scope_and_provider_gate(documents, scope, allowed, admin, available, default_group_for_unit_doubles):
    default_group_for_unit_doubles(personalProviders=allowed or admin)
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=admin)
    provider = LlmProviderConfig(name="Personal", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="chat")
    documents[AiProviderSettings, None] = AiProviderSettings()
    documents[UserAiSettings, user.id] = UserAiSettings(providers=[provider], models=[model])
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = user
    result = await get_defaults(user, db, scope)
    assert result["effective"]["defaultModelId"] is result["configured"]["defaultModelId"] is None


def test_default_templates_and_invalid_agent_selection():
    default, coding = SessionTemplatesSettings().templates
    assert [(item.name, item.agent_ids, item.start_agent_id, item.memory_mode, item.snapshot().worktrees_enabled) for item in (default, coding)] == [
        ("Default", [GENERAL_PROFILE_ID, SYSADMIN_PROFILE_ID], GENERAL_PROFILE_ID, "full", False),
        ("Coding", [PLAN_PROFILE_ID, BUILD_PROFILE_ID, INTERACTIVE_PROFILE_ID], PLAN_PROFILE_ID, "on_demand", True),
    ]
    assert SessionTemplate.model_validate({**coding.model_dump(), "memory_mode": "read_only"}).memory_mode == "read_only"
    with pytest.raises(ValidationError):
        SessionTemplate(name="Invalid", agent_ids=[PLAN_PROFILE_ID], start_agent_id=BUILD_PROFILE_ID)


def test_stored_coding_template_only_backfills_missing_keyboard_selection():
    data = SessionTemplatesSettings().templates[1].model_dump(exclude={"keyboard_agent_ids"})
    assert SessionTemplate.model_validate(data).keyboard_agent_ids == [PLAN_PROFILE_ID, BUILD_PROFILE_ID]
    assert SessionTemplate.model_validate({**data, "keyboard_agent_ids": None}).keyboard_agent_ids is None
    assert SessionTemplate.model_validate({**data, "agent_ids": [PLAN_PROFILE_ID]}).keyboard_agent_ids is None
    with pytest.raises(ValidationError, match="keyboard switching must reference unique selected agents"):
        SessionTemplate.model_validate({**data, "keyboard_agent_ids": [SYSADMIN_PROFILE_ID]})


@pytest.mark.parametrize("enabled", [None, False, True])
def test_stored_coding_template_defaults_worktrees_without_overriding_explicit_choice(enabled):
    data = SessionTemplatesSettings().templates[1].model_dump()
    if enabled is None:
        del data["worktrees_enabled"]
    else:
        data["worktrees_enabled"] = enabled
    assert SessionTemplate.model_validate(data).worktrees_enabled is (enabled is not False)


def test_interactive_migration_preserves_customized_agent_selection():
    path = Path(__file__).parents[1] / "alembic/versions/9c2944bb95db_interactive_profile.py"
    spec = importlib.util.spec_from_file_location("interactive_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    original = {"id": str(CODING_TEMPLATE_ID), "agent_ids": [str(PLAN_PROFILE_ID), str(BUILD_PROFILE_ID)], "start_agent_id": str(PLAN_PROFILE_ID)}
    customized = {**original, "agent_ids": [str(BUILD_PROFILE_ID)]}
    data = {"templates": [original.copy(), customized.copy()]}
    migration._update_templates(data)
    assert [item["agent_ids"] for item in data["templates"]] == [
        [str(PLAN_PROFILE_ID), str(BUILD_PROFILE_ID), str(INTERACTIVE_PROFILE_ID)], customized["agent_ids"],
    ]


@pytest.mark.parametrize("by_alias", [False, True])
def test_interactive_downgrade_removes_unselected_model_override(by_alias):
    path = Path(__file__).parents[1] / "alembic/versions/9c2944bb95db_interactive_profile.py"
    spec = importlib.util.spec_from_file_location("interactive_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    template = SessionTemplatesSettings().templates[1]
    template.agent_models[INTERACTIVE_PROFILE_ID] = ChatModelOverride(reasoning_effort="high")
    data = {"templates": [template.model_dump(mode="json", by_alias=by_alias)]}
    migration._update_templates(data, downgrade=True)
    assert SessionTemplate.model_validate(data["templates"][0]).agent_models == {}


@pytest.mark.parametrize("legacy_key", ["message_size", "messageSize"])
def test_legacy_message_size_loads_without_being_written_again(legacy_key):
    template = SessionTemplatesSettings().templates[1]
    profile = template.snapshot()
    for model in (template, profile):
        data = model.model_dump(mode="json")
        assert type(model).model_validate({**data, legacy_key: "small"}).model_dump(mode="json") == data


@pytest.mark.parametrize("admin", [False, True])
async def test_personal_model_defaults_group_access(documents, admin, monkeypatch):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=admin)
    db = AsyncMock(spec=AsyncSession)
    access = group_access.FULL_ACCESS.model_copy(update={"modelDefaults": admin})
    monkeypatch.setattr(group_access, "group_access_map", AsyncMock(return_value={user.id: access}))
    personal_model = uuid4()
    provider = LlmProviderConfig(name="Provider", adapter_type="openai-compatible")
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[ModelConfig(id=personal_model, provider_id=provider.id, model_id="personal")])
    documents[ModelDefaultsSettings, None] = ModelDefaultsSettings(profile_models={PLAN_PROFILE_ID: ChatModelOverride(reasoning_effort="low")})
    documents[UserModelDefaultsSettings, user.id] = UserModelDefaultsSettings(default_model_id=personal_model, profile_models={PLAN_PROFILE_ID: ChatModelOverride(reasoning_effort="high")})
    ai = await load_effective_ai(db, user.id)
    assert (ai.default_model_id, ai.profile_models[PLAN_PROFILE_ID].reasoning_effort) == (personal_model if admin else None, "high" if admin else "low")
    if admin:
        await save_defaults(ModelDefaults(profile_models={}), user, db, "personal")
    else:
        with pytest.raises(ApiError, match="modelDefaults.personalDisabled"):
            await save_defaults(ModelDefaults(), user, db, "personal")


async def test_saving_visible_defaults_keeps_restricted_choices(documents, default_group_for_unit_doubles):
    user = UserAccount(id=uuid4(), group_id="user")
    db = AsyncMock(spec=AsyncSession)
    provider = LlmProviderConfig(name="Restricted", adapter_type="openai-compatible")
    chat = ModelConfig(provider_id=provider.id, model_id="chat")
    speech = ModelConfig(provider_id=provider.id, model_id="speech", capabilities=[ModelCapability.SPEECH_GENERATION])
    documents[AiProviderSettings, None] = AiProviderSettings(providers=[provider], models=[chat, speech])
    default_group_for_unit_doubles(providers=())
    stored = UserModelDefaultsSettings(
        default_model_id=chat.id, reasoning_effort="high", subagent_model_id=chat.id,
        profile_models={PLAN_PROFILE_ID: ChatModelOverride(model_id=chat.id, reasoning_effort="low")},
        speech_generation_voices={speech.id: "voice"},
    )
    documents[UserModelDefaultsSettings, user.id] = stored
    visible = (await get_defaults(user, db))["configured"]
    await save_defaults(ModelDefaults.model_validate({**visible, "subagentInheritance": "active"}), user, db)
    assert documents[UserModelDefaultsSettings, user.id] == stored.model_copy(update={
        "subagent_model_id": None, "subagent_inheritance": "active",
    })


async def test_personal_template_group_access(documents, monkeypatch):
    user = UserAccount(id=uuid4(), group_id="user")
    db = AsyncMock(spec=AsyncSession)
    own = SessionTemplate(name="Own", agent_ids=[GENERAL_PROFILE_ID], start_agent_id=GENERAL_PROFILE_ID)
    await save_template(own.id, own, user, db)
    assert (await load_template(db, user.id, own.id)).id == own.id

    permissions = group_access.FULL_ACCESS.model_dump(exclude={"sessionTemplates"})
    access = group_access.GroupAccess.model_validate(permissions)
    monkeypatch.setattr(group_access, "group_access_map", AsyncMock(return_value={user.id: access}))
    result = await list_templates(user, db)
    assert result["personalSettingsEnabled"] is False
    assert [item["scope"] for item in result["templates"]] == ["instance", "instance"]
    with pytest.raises(SessionServiceError, match="sessionTemplate.notFound"):
        await load_template(db, user.id, own.id)
    with pytest.raises(ApiError, match="auth.groupDenied"):
        await list_templates(user, db, "personal")
    with pytest.raises(ApiError, match="auth.groupDenied"):
        await save_template(own.id, own, user, db)
    with pytest.raises(ApiError, match="auth.groupDenied"):
        await delete_template(own.id, user, db)
    assert documents[UserSessionTemplatesSettings, user.id].templates == [own]


async def test_template_mutations_enforce_scope_and_default_protection(documents):
    user = UserAccount(id=uuid4(), username="owner", password_hash="hash", is_admin=False)
    db = AsyncMock(spec=AsyncSession)
    template = SessionTemplatesSettings().templates[0]
    with pytest.raises(ApiError, match="auth.adminRequired"):
        await save_template(template.id, template, user, db, "instance")
    with pytest.raises(ApiError, match="validation.invalidChoice"):
        await save_template(template.id, template, user, db, "personal")
    with pytest.raises(SessionServiceError, match="sessionTemplate.notFound"):
        await load_template(db, user.id, uuid4())
    user.is_admin = True
    with pytest.raises(ApiError, match="sessionTemplate.defaultProtected"):
        await delete_template(DEFAULT_TEMPLATE_ID, user, db, "instance")


async def test_run_start_rejects_agent_outside_session_selection(monkeypatch):
    from mato_loop_backend.agent.run_contracts import AgentRunError
    from mato_loop_backend.agent.runtime import AgentRuntime

    session = ChatSession(id=uuid4(), user_id=uuid4(), agent_profile_id=PLAN_PROFILE_ID, session_profile={"agent_ids": [str(PLAN_PROFILE_ID)]})
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, False, None]
    monkeypatch.setattr("mato_loop_backend.sessions.archive.is_session_archived", AsyncMock(return_value=False))
    monkeypatch.setattr(AgentRuntime, "_ensure_user_active", AsyncMock())
    with pytest.raises(AgentRunError, match="agentProfile.selectedUnavailable"):
        await AgentRuntime.start(db, session, "Task", agent_profile_id_override=BUILD_PROFILE_ID)

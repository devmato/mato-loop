"""Shared scripted-provider setup for runtime orchestration tests."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.automations import AutomationService
from mato_loop_backend.events import run_events
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    Message,
    MessageAttachment,
    WebSearchPolicy,
)
from mato_loop_backend.providers.base import ProviderResult, ToolCall
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings import (
    AgentIdentitySettings,
    AgentRuntimeSettings,
    AiProviderSettings,
    AiSettings,
    GeneralSettings,
    InstanceLimits,
    InstanceSkillsSettings,
    IntegrationSettings,
    MemorySettings,
    SettingsStore,
    SkillsSettings,
    ToolSettings,
    UserProfileSettings,
)
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelConfig,
    ModelDefaultsSettings,
    TrustLevel,
    UserPreferences,
)
from mato_loop_backend.tools.catalog import tool_registry
from mato_loop_backend.tools.contracts import ToolResult

SOURCE_ID = "src-test"
SOURCE_URL = "https://example.test/source"
SOURCE_TITLE = "Quelle"
SOURCE_CITATION = f"[{SOURCE_TITLE}]({SOURCE_URL})"


def _search_call(call_id: str, query: str) -> ToolCall:
    return ToolCall(id=call_id, name="web_search", arguments={"query": query})


def _search_result(*, empty: bool = False) -> ToolResult:
    if empty:
        return ToolResult.json([], metadata={"resultCount": 0, "sources": []})
    source = {
        "sourceId": SOURCE_ID,
        "title": SOURCE_TITLE,
        "url": SOURCE_URL,
        "kind": "search",
    }
    return ToolResult.json(
        [{**source, "snippet": "Aktuelle Information"}],
        metadata={"resultCount": 1, "sources": [source]},
    )


async def _mock_turn_settings(db, user_id):
    return (
        await SettingsStore.load(db, AgentRuntimeSettings),
        await SettingsStore.load(db, InstanceLimits),
        await SettingsStore.load(db, MemorySettings, user_id=user_id),
    )


def scripted_provider(monkeypatch, respond):
    """Give scripts only the selected chat inputs, never the protection key or cache."""
    async def complete_chat(db, *, prepared_request, usage_context, before_transport, **kwargs):
        candidate = prepared_request._claim(usage_context, before_transport)
        await before_transport()
        assert prepared_request.committed
        inputs = candidate._inputs
        if prepared_request.max_output_tokens is not None:
            kwargs["max_output_tokens"] = prepared_request.max_output_tokens
        return await respond(
            db, prepared_request=prepared_request, usage_context=usage_context,
            messages=candidate.source_messages, tools=inputs.tools, model=inputs.model, provider=inputs.provider,
            tool_choice=inputs.tool_choice, timeout=inputs.timeout, target_trust_level=inputs.trust,
            pseudonymization_enabled=inputs.protected, prompt_cache_key=inputs.cache_key, reasoning_effort=inputs.effort,
            estimated_input_tokens=candidate.input_tokens, reserved_output_tokens=prepared_request.reserved_output_tokens,
            safety_reserve_tokens=prepared_request.safety_reserve_tokens, **kwargs,
        )

    monkeypatch.setattr(ProviderService, "complete_chat", staticmethod(complete_chat))


def observe_context(monkeypatch):
    build = ContextManager.build
    projections = []

    async def observe(*args, **kwargs):
        projections.append(kwargs)
        return await build(*args, **kwargs)

    monkeypatch.setattr(ContextManager, "build", staticmethod(observe))
    return projections


async def _runtime_setup(
    monkeypatch,
    results: list[ProviderResult],
    *,
    max_tool_calls: int | None = 25,
    search_policy: WebSearchPolicy = WebSearchPolicy.AVAILABLE,
    active_supports_image_input: bool = False,
    vision_fallback: bool = False,
    vision_fallback_private: bool = False,
    tool_result: ToolResult | None = None,
    skills: SkillsSettings | list | None = None,
    streamed_contents: list[str | None] | None = None,
    integration_settings: IntegrationSettings | None = None,
    execution_agent_id=None,
    execution_operations: tuple[str, ...] = (),
    user_image: bool = False,
    user_image_count: int = 1,
    downloaded_image: bool = False,
    user_content: str = "Aktuelle Frage",
    user_trust_level: TrustLevel | None = None,
    reasoning_effort: str | None = None,
    model_id: str = "local-model",
    safety_reserve_tokens: int = 4_096,
    integration_tool_loading: str = "all",
):
    provider = LlmProviderConfig(
        name="Local",
        adapter_type="openai-compatible",
        config={"base_url": "https://llm.example.test/v1"},
    )
    model = ModelConfig(
        provider_id=provider.id,
        model_id=model_id,
        supports_image_input=active_supports_image_input,
    )
    vision_model = (
        ModelConfig(
            provider_id=provider.id,
            model_id="vision-model",
            supports_image_input=True,
            supports_tools=False,
            trust_level=(TrustLevel.PRIVATE if vision_fallback_private else None),
        )
        if vision_fallback
        else None
    )
    ai_settings = AiSettings(
        providers=[provider],
        models=[item for item in (model, vision_model) if item is not None],
    )
    model_defaults = ModelDefaultsSettings(default_model_id=model.id, vision_model_id=vision_model.id if vision_model else None)
    runtime_settings = AgentRuntimeSettings(safety_reserve_tokens=safety_reserve_tokens)
    session = ChatSession(
        id=uuid4(),
        user_id=uuid4(),
        title="Test",
        model_config_id=model.id,
        memory_mode="disabled",
        web_search_policy=search_policy.value,
        reasoning_effort=reasoning_effort,
    )
    run = AgentRun(
        id=uuid4(),
        session_id=session.id,
        status="running",
        execution_agent_id=execution_agent_id,
        execution_operations=list(execution_operations),
    )
    user = Message(
        id=uuid4(),
        session_id=session.id,
        role="user",
        content=user_content,
        provider_data={"_matoloop": {"maxToolCallsByRun": {str(run.id): max_tool_calls}}},
        trust_level=user_trust_level.value if user_trust_level is not None else None,
    )
    run.input_message_id = user.id
    if isinstance(skills, list):
        from skill_helpers import store_skill

        import mato_loop_backend.agent.loop as skill_loop
        from mato_loop_backend.files.service import RootFileService
        from mato_loop_backend.files.storage import SessionStorage
        from mato_loop_backend.skill_storage import SkillStorage

        skills = SkillsSettings(skills=[store_skill(skill, session.user_id) for skill in skills])
        storage = SessionStorage(SkillStorage().root.parent / "runtime-sessions")
        storage.provision(session.id)
        monkeypatch.setattr(skill_loop, "RootFileService", lambda session_id, **kwargs: RootFileService(session_id, session_storage=storage))
    records = [user]
    if user_image:
        user.attachments = [
            MessageAttachment(
                id=uuid4(),
                message_id=user.id,
                position=position,
                kind="image",
                category="user_upload",
                purpose="attachment",
                mime_type="image/png",
                size_bytes=100,
                sha256="a" * 64,
                file_path=f"attachments/{uuid4()}/reference.png",
                filename=f"reference-{position}.png",
            )
            for position in range(user_image_count)
        ]
    if downloaded_image:
        records.append(Message(
            id=uuid4(), session_id=session.id, role="assistant", content="",
            tool_calls=[{"id": "fetch", "name": "read", "arguments": {"root": "session", "path": "drawing.pdf", "pdf_pages": [2]}}],
            provider_data={"_matoloop": {"runId": str(run.id)}},
        ))
        tool_message = Message(
            id=uuid4(),
            session_id=session.id,
            role="tool",
            content='{"attachments":[{"filename":"drawing-page-2.jpg","pageNumber":2}]}',
            tool_call_id="fetch",
            provider_data={"_matoloop": {"runId": str(run.id), "toolName": "read"}},
            trust_level=TrustLevel.PUBLIC.value,
        )
        tool_message.attachments = [
            MessageAttachment(
                id=uuid4(),
                message_id=tool_message.id,
                position=0,
                kind="image",
                category="downloaded",
                purpose="artifact",
                mime_type="image/jpeg",
                size_bytes=100,
                sha256="b" * 64,
                file_root_id=session.id,
                file_id=uuid4(),
                file_revision=1,
                file_path="drawing-page-2.jpg",
                filename="drawing-page-2.jpg",
                metadata_json={"pageNumber": 2},
            )
        ]
        records.append(tool_message)
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = session
    # Mirror SQLAlchemy's insert defaults before the next turn pairs messages by ID.
    def flush():
        for call in db.add.call_args_list:
            if isinstance(row := call.args[0], Message) and row.id is None:
                row.id = uuid4()

    db.flush.side_effect = flush
    if execution_agent_id is not None:
        db.scalars.return_value = SimpleNamespace(all=lambda: [execution_agent_id])

    async def load_settings(_db, settings_type, **_kwargs):
        return {
            AiProviderSettings: ai_settings,
            AgentIdentitySettings: AgentIdentitySettings(),
            AgentRuntimeSettings: runtime_settings,
            GeneralSettings: GeneralSettings(),
            InstanceLimits: InstanceLimits(),
            InstanceSkillsSettings: InstanceSkillsSettings(),
            MemorySettings: MemorySettings(enabled=False),
            IntegrationSettings: integration_settings or IntegrationSettings(),
            SkillsSettings: skills or SkillsSettings(),
            ToolSettings: ToolSettings(
                public_permissions={"policies": {"skills.load": "auto"}}
            ),
            UserProfileSettings: UserProfileSettings(),
            UserPreferences: UserPreferences(),
        }[settings_type]

    async def load_optional(_db, settings_type, **_kwargs):
        from mato_loop_backend.settings.models import GENERAL_PROFILE_ID, AgentProfilesSettings

        if settings_type is AgentProfilesSettings:
            # Existing scripted calls test execution workflows, not discovery.
            return AgentProfilesSettings(builtin_access_overrides={GENERAL_PROFILE_ID: {
                "integration_tool_loading": integration_tool_loading,
            }})
        return model_defaults if settings_type is ModelDefaultsSettings else None

    projections = observe_context(monkeypatch)

    requests = []
    queue = list(results)
    streamed_queue = list(streamed_contents) if streamed_contents is not None else None

    async def complete(_db, **kwargs):
        requests.append(kwargs)
        result = queue.pop(0)
        streamed_content = (
            streamed_queue.pop(0) if streamed_queue is not None else result.content
        )
        if streamed_content and kwargs.get("on_delta"):
            await kwargs["on_delta"](streamed_content)
        return result

    events = []

    async def publish(_run_id, event):
        events.append(event)

    monkeypatch.setattr(SettingsStore, "load", load_settings)
    monkeypatch.setattr(SettingsStore, "load_turn_settings", _mock_turn_settings)
    monkeypatch.setattr(SettingsStore, "load_optional", load_optional)
    monkeypatch.setattr(AgentRuntime, "_records", AsyncMock(return_value=records))
    monkeypatch.setattr(AutomationService, "session_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(AgentRuntime, "_finalize_run_files", AsyncMock())
    scripted_provider(monkeypatch, complete)
    # Media helper requests share this fixture's response queue with chat.
    monkeypatch.setattr(ProviderService, "complete", staticmethod(complete))
    monkeypatch.setattr(
        tool_registry,
        "_execute_definition",
        AsyncMock(return_value=tool_result or _search_result()),
    )
    monkeypatch.setattr(run_events, "publish", publish)
    return db, run, requests, projections, events


async def _enable_runtime_wire_context(monkeypatch, db, run, api_type):
    """Keep every scripted exchange in the chat for provider serialization tests."""
    monkeypatch.setattr(ProviderService, "count_input_tokens", AsyncMock(return_value=None))
    db.get.return_value.session_type = "chat"
    records = await AgentRuntime._records(db, run.session_id)

    def add(item):
        if isinstance(item, Message):
            item.id = item.id or uuid4()
            item.created_at = item.created_at or datetime.now(UTC)
            records.append(item)

    db.add.side_effect = add
    settings = await SettingsStore.load(db, AiProviderSettings)
    provider = settings.providers[0]
    provider.config["api_type"] = api_type
    provider.pseudonymization_enabled = False
    if api_type == "messages":
        provider.adapter_type = "anthropic"
        provider.credential_id = uuid4()
        settings.models[0].model_id = "claude-haiku-5-5"


def _assert_wire_append(before, after, history_key):
    def history(body):
        if "system" not in body:
            return body[history_key]
        # Anthropic can grow a same-role message and moves its conversation cache breakpoint.
        return [(message["role"], {key: value for key, value in block.items() if key != "cache_control"})
                for message in body[history_key] for block in message["content"]]

    retained, current = history(before), history(after)
    if tuple(before) != tuple(after):
        pytest.fail("Wire envelope keys or their order changed")
    for key in (before.keys() | after.keys()) - {history_key}:
        if key not in before or key not in after or json.dumps(before[key]) != json.dumps(after[key]):
            pytest.fail(f"Wire prefix changed in {key}")
    if len(current) <= len(retained):
        pytest.fail(f"Expected append at {history_key}[{len(retained) + 1}]")
    for position, (original, replay) in enumerate(zip(retained, current, strict=False), 1):
        if json.dumps(original) != json.dumps(replay):
            kind = original[0] if isinstance(original, tuple) else original.get("role") or original.get("type")
            pytest.fail(f"Wire history changed at {history_key}[{position}] ({kind})")
    return retained, current[len(retained):]


def _assistant_messages(db) -> list[Message]:
    return [
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], Message) and call.args[0].role == "assistant"
    ]


def _tool_messages(db) -> list[Message]:
    return [
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], Message) and call.args[0].role == "tool"
    ]

import asyncio
import json
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, Response
from sqlalchemy import create_engine, delete, select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from mato_loop_backend import outlook
from mato_loop_backend.agent import loop, runtime
from mato_loop_backend.agent.noninteractive import NoninteractiveRun
from mato_loop_backend.api import websocket_access
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import outlook as routes
from mato_loop_backend.auth.sessions import (
    create_login_session,
    hash_token,
    require_login_session,
    require_user,
)
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, get_db_session
from mato_loop_backend.integrations.microsoft365 import adapter
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    LoginSession,
    UserAccount,
)
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionRequest
from mato_loop_backend.providers.base import ProviderError, ProviderResult, ToolCall
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings.effective import (
    EffectiveAgentProfiles,
    apply_integration_permissions,
)
from mato_loop_backend.settings.models import (
    WRITING_STYLE_SKILL_ID,
    AgentProfile,
    AiSettings,
    ChatModelOverride,
    IntegrationInstance,
    IntegrationSettings,
    LlmProviderConfig,
    ModelConfig,
    ToolExecutionPolicy,
    ToolSettings,
    TrustLevel,
)


async def test_outlook_and_browser_sessions_are_scoped_at_http_endpoints(monkeypatch):
    engine = create_engine("sqlite://")
    UserAccount.__table__.create(engine)
    LoginSession.__table__.create(engine)
    session = Session(engine, expire_on_commit=False)

    class AsyncSessionAdapter:
        def add(self, obj):
            session.add(obj)

        async def flush(self):
            session.flush()

        async def commit(self):
            session.commit()

        async def scalar(self, statement):
            return session.scalar(statement)

        async def get(self, model, key):
            return session.get(model, key)

        async def execute(self, statement):
            return session.execute(statement)

    db = AsyncSessionAdapter()

    class DbContext:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(websocket_access, "AsyncSessionFactory", DbContext)
    user = UserAccount(id=uuid4(), username="test", is_active=True)
    session.add(user)
    session.commit()
    browser_token, _ = await create_login_session(db, user)
    legacy_token = "old-outlook-token"
    session.add(
        LoginSession(
            user_id=user.id,
            token_hash=hash_token(f"outlook:{legacy_token}"),
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    session.commit()

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db_session] = lambda: db

    @app.get("/browser")
    async def browser(_user: Annotated[UserAccount, Depends(require_user)]):
        return {"ok": True}

    @app.get("/login")
    async def login(_login: Annotated[LoginSession, Depends(require_login_session)]):
        return {"ok": True}

    @app.get("/outlook/check")
    async def outlook_check(_user: Annotated[UserAccount, Depends(routes.require_outlook_user)]):
        return {"ok": True}

    cookie = get_runtime_config().session_cookie_name
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="https://test"
        ) as client:
            response = await client.post("/outlook/token", cookies={cookie: browser_token})
            assert response.status_code == 200
            outlook_token = response.json()["token"]
            assert (
                await client.get("/browser", cookies={cookie: browser_token})
            ).status_code == 200
            assert (
                await client.get("/browser", cookies={cookie: outlook_token})
            ).status_code == 401
            # Native push and CarPlay authenticate the login session itself.
            assert (await client.get("/login", cookies={cookie: browser_token})).status_code == 200
            assert (await client.get("/login", cookies={cookie: outlook_token})).status_code == 401
            assert (
                await client.get("/browser", cookies={cookie: f"outlook:{legacy_token}"})
            ).status_code == 401
            assert (
                await client.get(
                    "/outlook/check", headers={"Authorization": f"Bearer {outlook_token}"}
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/outlook/check", headers={"Authorization": f"Bearer {browser_token}"}
                )
            ).status_code == 401
            assert (
                await websocket_access._browser_login(
                    SimpleNamespace(cookies={cookie: browser_token})
                )
                is not None
            )
            assert (
                await websocket_access._browser_login(
                    SimpleNamespace(cookies={cookie: outlook_token})
                )
                is None
            )
            assert (
                await websocket_access._browser_login(
                    SimpleNamespace(cookies={cookie: f"outlook:{legacy_token}"})
                )
                is None
            )
            assert (
                await client.post("/outlook/token", cookies={cookie: outlook_token})
            ).status_code == 401
            assert (
                await client.delete(
                    "/outlook/token", headers={"Authorization": f"Bearer {browser_token}"}
                )
            ).status_code == 204
            assert (
                await client.get("/browser", cookies={cookie: browser_token})
            ).status_code == 200
            assert (
                await client.delete(
                    "/outlook/token", headers={"Authorization": f"Bearer {outlook_token}"}
                )
            ).status_code == 204
            assert (
                await client.get(
                    "/outlook/check", headers={"Authorization": f"Bearer {outlook_token}"}
                )
            ).status_code == 401
    finally:
        session.close()
        engine.dispose()


async def test_outlook_validates_explicit_model_without_falling_back(monkeypatch):
    provider = LlmProviderConfig(name="Test provider", adapter_type="openai-compatible")
    default = ModelConfig(provider_id=provider.id, model_id="default")
    chosen = ModelConfig(provider_id=provider.id, model_id="chosen")
    unavailable = ModelConfig(provider_id=provider.id, model_id="disabled", enabled=False)
    binding = {"model_id": str(default.id)}
    router = LlmProviderConfig(name="Router", adapter_type="adaptive", config={"classifier": binding})
    adaptive = ModelConfig(
        provider_id=router.id, model_id="auto",
        config={role: binding.copy() for role in ("fast", "thorough", "expert")},
    )
    profile = AgentProfile(name="Default", instructions="Help the user.")
    writer = AgentProfile(name="Writer", instructions="Write formally.")
    settings = AiSettings(
        providers=[provider, router], models=[default, chosen, unavailable, adaptive], default_model_id=default.id,
        profile_models={writer.id: ChatModelOverride(model_id=chosen.id)},
    )
    monkeypatch.setattr(routes, "load_effective_ai", AsyncMock(return_value=settings))
    monkeypatch.setattr(
        routes, "load_effective_agent_profiles",
        AsyncMock(return_value=EffectiveAgentProfiles(True, [profile, writer], profile.id)),
    )
    monkeypatch.setattr(
        routes.SettingsStore,
        "load",
        AsyncMock(return_value=SimpleNamespace(request_timeout_seconds=60)),
    )
    summary = "### Summary\n\n- **Deadline:** Thursday"
    monkeypatch.setattr(outlook, "load_effective_integrations", AsyncMock(return_value=IntegrationSettings()))
    load_tools = AsyncMock(return_value=(ToolSettings(), profile))
    monkeypatch.setattr(outlook, "load_agent_profile_tools", load_tools)
    complete = AsyncMock(return_value=(summary, False))
    monkeypatch.setattr(runtime.AgentRuntime, "run_noninteractive", complete)
    db, user = AsyncMock(), SimpleNamespace(id=uuid4())

    inventory = await routes.outlook_models(db, user, Response())
    assert [item.id for item in inventory.models] == [default.id, chosen.id]
    assert [(item.id, item.model_id) for item in inventory.agent_profiles] == [
        (profile.id, None), (writer.id, chosen.id),
    ]
    # The default can change after the pane loaded; an implicit request uses the current one.
    routes.load_effective_agent_profiles.return_value = EffectiveAgentProfiles(
        True, [profile, writer], writer.id
    )
    request = routes.OutlookInput(
        action="summarize", modelId=chosen.id, subject="Test", body="Test message"
    )
    result = await routes.outlook_generate(request, db, user, Response())
    assert result.text == summary
    db.add.assert_not_called()
    assert complete.call_args.kwargs["model"].id == chosen.id
    assert load_tools.call_args.args[2] == writer.id
    assert "Return Markdown." in complete.call_args.kwargs["options"].workflow
    await routes.outlook_generate(
        request.model_copy(update={"model_id": None, "agent_profile_id": profile.id}), db, user, Response()
    )
    assert complete.call_args.kwargs["model"].id == default.id
    assert load_tools.call_args.args[2] == profile.id
    with pytest.raises(ApiError, match="agentProfile.selectedUnavailable"):
        await routes.outlook_generate(
            request.model_copy(update={"agent_profile_id": uuid4()}), db, user, Response()
        )
    for model_id in (unavailable.id, adaptive.id):
        with pytest.raises(ApiError, match="provider.modelUnavailable"):
            await routes.outlook_generate(
                request.model_copy(update={"model_id": model_id}), db, user, Response()
            )
    assert complete.await_count == 2

    async def fail(_db, *, options, **_kwargs):
        options.on_phase(None)
        raise ProviderError("Private transport details", code="provider.timeout")

    complete.side_effect = fail
    stream = await routes.outlook_generate(
        request, db, user, Response(), accept="text/event-stream"
    )
    events = [json.loads(chunk.removeprefix("data: ")) async for chunk in stream.body_iterator]
    assert events == [
        {"step": "summarizing"},
        {"error": ApiError(504, "provider.timeout").error.payload()},
    ]


async def test_outlook_quick_revision_does_not_offer_research_tools(monkeypatch):
    provider = LlmProviderConfig(name="Test provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test", supports_tools=True)
    profile = AgentProfile(name="Default", instructions="Help the user.")
    monkeypatch.setattr(
        routes,
        "load_effective_ai",
        AsyncMock(
            return_value=AiSettings(
                providers=[provider],
                models=[model],
                default_model_id=model.id,
            )
        ),
    )
    monkeypatch.setattr(
        routes, "load_effective_agent_profiles",
        AsyncMock(return_value=EffectiveAgentProfiles(True, [profile], profile.id)),
    )
    monkeypatch.setattr(
        routes.SettingsStore,
        "load",
        AsyncMock(return_value=SimpleNamespace(request_timeout_seconds=5)),
    )
    monkeypatch.setattr(
        outlook, "load_effective_integrations", AsyncMock(return_value=IntegrationSettings())
    )
    monkeypatch.setattr(
        outlook, "load_agent_profile_tools", AsyncMock(return_value=(ToolSettings(), profile))
    )
    monkeypatch.setattr(outlook, "_writing_examples", AsyncMock(return_value=""))
    complete = AsyncMock(return_value=("Short reply", False))
    monkeypatch.setattr(runtime.AgentRuntime, "run_noninteractive", complete)

    request = routes.OutlookInput(
        action="revise_reply",
        subject="Pilot",
        body="Question",
        previousDraft="Long reply",
        replyInstructions="Shorter",
        allowResearch=False,
    )
    await routes.outlook_generate(request, AsyncMock(), SimpleNamespace(id=uuid4()), Response())
    assert complete.call_args.kwargs["options"].allowed_actions == {}


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("automatic", PermissionDecision.ALLOW),
        ("approval", PermissionDecision.DENY),
        ("persistent_session_approval", PermissionDecision.DENY),
        ("different_integration", PermissionDecision.DENY),
        ("unlisted_action", PermissionDecision.DENY),
        ("sensitive_approval", PermissionDecision.DENY),
    ],
)
async def test_outlook_noninteractive_read_never_uses_approval(monkeypatch, scenario, expected):
    integration_id = uuid4()
    request = PermissionRequest(
        capability="mail.read",
        resource_type="integration_operation",
        resource_scope=str(integration_id),
        action_kind="read",
        risk_level="low",
        title="Read",
        summary="Read mail",
        policy_integration_id=integration_id,
        sensitive_access=scenario == "sensitive_approval",
    )
    # The execution policy belongs to the run; retention of the session does not change it.
    session_type = "chat" if scenario == "persistent_session_approval" else "ephemeral"
    context = SimpleNamespace(
        session=ChatSession(id=uuid4(), user_id=uuid4(), session_type=session_type),
        tool_call=ToolCall("call", "m365_search", {}),
        bound_options={"integration_id": str(integration_id)},
        current_integrations=AsyncMock(return_value=IntegrationSettings()),
        db=AsyncMock(),
        root_files=SimpleNamespace(),
        model_trust_level=TrustLevel.PUBLIC,
    )
    profile = AgentProfile(name="Default", instructions="Help the user.")
    inputs = runtime._AuthorizationInputs(
        context.session.id, None, profile.id, ToolSettings(), profile, IntegrationSettings(), None,
    )
    run = AgentRun(id=uuid4(), session_id=context.session.id, trust_level=TrustLevel.PUBLIC.value)
    run._noninteractive = NoninteractiveRun(
        "", {} if scenario == "unlisted_action" else {"m365_search": "mail.read"},
        lambda _: None, 5, "outlook", 4, 1400,
    )
    monkeypatch.setattr(runtime.AgentRuntime, "_ensure_user_active", AsyncMock())
    monkeypatch.setattr(runtime.AgentRuntime, "_load_authorization_inputs", AsyncMock(return_value=inputs))
    monkeypatch.setattr(
        runtime.agent_run_support,
        "_tool_policy",
        lambda _settings, _integrations, permission, **_kwargs: (
            ToolExecutionPolicy.ASK
            if scenario == "sensitive_approval" and permission.capability == "sensitive_data.access"
            else ToolExecutionPolicy.AUTO
        ),
    )
    monkeypatch.setattr(
        runtime.PermissionPolicy,
        "evaluate",
        AsyncMock(return_value=PermissionDecision.ASK if "approval" in scenario and scenario != "sensitive_approval" else PermissionDecision.ALLOW),
    )

    assert await runtime.AgentRuntime._authorize(
        context.db, run, context.session, context.tool_call, request, context.root_files,
        bound_integration_id=str(uuid4() if scenario == "different_integration" else integration_id),
    ) == expected


@pytest.mark.parametrize(("policy", "scenario"), [
    (ToolExecutionPolicy.AUTO, "research"),
    (ToolExecutionPolicy.ASK, "research"),
    (ToolExecutionPolicy.AUTO, "cancel"),
    (ToolExecutionPolicy.AUTO, "no_tools"),
    (ToolExecutionPolicy.AUTO, "error"),
])
async def test_outlook_revision_uses_shared_runtime_and_removes_internal_session(
    request, monkeypatch, policy, scenario,
):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires migrated development PostgreSQL")
    provider = LlmProviderConfig(name="Test provider", adapter_type="openai-compatible")
    model = ModelConfig(provider_id=provider.id, model_id="test", supports_tools=scenario != "no_tools")
    owner = uuid4()
    instance = IntegrationInstance(
        name="Mail",
        integration_type="microsoft365",
        adapter_type="microsoft_graph",
        owner_id=owner,
        credential_id=uuid4(),
        config={"tenant_id": str(uuid4()), "client_id": str(uuid4()), "auth_flow": "device_code"},
    )
    instance.permissions.public_permissions.policies["mail.read"] = policy
    integrations = IntegrationSettings(instances=[instance])
    profile = AgentProfile(name="Default", instructions="Help the user.")
    settings = ToolSettings()
    settings._agent_profile = profile
    settings._trust_level = provider.trust_level
    apply_integration_permissions(settings, integrations, profile.id)
    load_profile = AsyncMock(return_value=(settings, profile))
    load_integrations = AsyncMock(return_value=integrations)
    monkeypatch.setattr(outlook, "load_agent_profile_tools", load_profile)
    monkeypatch.setattr(outlook, "load_effective_integrations", load_integrations)
    monkeypatch.setattr(runtime, "load_agent_profile_tools", load_profile)
    monkeypatch.setattr(runtime, "load_effective_integrations", load_integrations)
    monkeypatch.setattr(loop, "load_agent_profile_tools", load_profile)
    monkeypatch.setattr(loop, "load_effective_integrations", load_integrations)
    monkeypatch.setattr(loop, "load_agent_profile", AsyncMock(return_value=profile))
    monkeypatch.setattr("mato_loop_backend.tools.access.load_agent_profile_tools", load_profile)
    monkeypatch.setattr(
        "mato_loop_backend.tools.context.load_effective_integrations", load_integrations
    )
    monkeypatch.setattr(
        "mato_loop_backend.tools.context.load_agent_profile", AsyncMock(return_value=profile)
    )
    reference = SimpleNamespace(id=WRITING_STYLE_SKILL_ID)
    skill = SimpleNamespace(resource_paths=["references/writing-examples.md"])
    monkeypatch.setattr(
        outlook.SkillService,
        "effective_references",
        AsyncMock(return_value=([(reference, owner)], True)),
    )
    monkeypatch.setattr(outlook.SkillService, "_definition", AsyncMock(return_value=skill))
    monkeypatch.setattr(
        outlook.SkillService, "read_text", AsyncMock(return_value={"text": "Hi there, thanks!"})
    )
    fetch = AsyncMock(return_value=([], None))
    monkeypatch.setattr(adapter, "access_token", AsyncMock(return_value="test-access"))
    monkeypatch.setattr(adapter.GraphClient, "page", fetch)
    ai = AiSettings(providers=[provider], models=[model], default_model_id=model.id)
    monkeypatch.setattr(routes, "load_effective_ai", AsyncMock(return_value=ai))
    monkeypatch.setattr(loop, "load_effective_ai", AsyncMock(return_value=ai))
    prefix = []
    provider_entered = asyncio.Event()

    async def complete(_db, *, messages, tools, **_kwargs):
        assert _kwargs["reserved_output_tokens"] <= _kwargs["max_output_tokens"]
        if scenario == "cancel":
            provider_entered.set()
            await asyncio.Future()
        if scenario == "error":
            raise runtime.AgentRunError("agent.emptyResponse")
        tool_results = [message for message in messages if message["role"] == "tool"]
        if not tool_results:
            assert "Return plain text without Markdown." in messages[0]["content"]
            assert "Use a valid fenced `mermaid`" not in messages[0]["content"]
            assert any("Return plain text only." in item["content"] for item in messages)
            mail_message = next(item for item in messages if item["role"] == "user" and '{"subject"' in item["content"])
            mail = mail_message["content"]
            assert json.JSONDecoder().raw_decode(mail, mail.index('{"subject"'))[0] == {
                "subject": "Pilot",
                "body": "What did we agree?",
                "previous_draft": "Let me check.",
                "reply_instructions": "Check earlier mail and make it warmer.",
                "writing_examples": "Hi there, thanks!",
            }
            if scenario == "no_tools":
                assert not tools
                return ProviderResult(content="Hi there, thanks!")
            assert {item["name"] for item in tools} >= {"m365_search", "m365_get_message"}
            assert not {"m365_send", "m365_draft", "m365_download"} & {
                item["name"] for item in tools
            }
            prefix.extend((item["role"], item["content"]) for item in messages[:messages.index(mail_message) + 1])
            return ProviderResult(
                tool_calls=[
                    ToolCall(
                        "find",
                        "m365_search",
                        {
                            "integration_id": str(instance.id),
                            "folder_id": "sentitems",
                            "query": "subject:pilot",
                        },
                    ),
                ]
            )
        assert ("permission.denied" in tool_results[-1]["content"]) == (
            policy == ToolExecutionPolicy.ASK
        )
        assert [(item["role"], item["content"]) for item in messages[:len(prefix)]] == prefix
        return ProviderResult(content="Hi there, thanks!")

    monkeypatch.setattr(ProviderService, "complete", complete)
    request = routes.OutlookInput(
        action="revise_reply",
        subject="Pilot",
        body="What did we agree?",
        previousDraft="Let me check.",
        replyInstructions="Check earlier mail and make it warmer.",
    )
    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    async with engine.connect() as connection, AsyncSessionFactory(bind=connection) as db:
        db.add(UserAccount(id=owner, username=f"outlook-{owner}", is_active=True))
        await db.commit()
        try:
            stream = await routes.outlook_generate(
                request, db, SimpleNamespace(id=owner), Response(), accept="text/event-stream",
            )
            async with aclosing(stream.body_iterator) as chunks:
                if scenario == "cancel":
                    await anext(chunks)
                    await anext(chunks)
                    await asyncio.wait_for(provider_entered.wait(), 5)
                else:
                    events = [json.loads(chunk.removeprefix("data: ")) async for chunk in chunks]
            assert await db.scalar(select(ChatSession.id).where(ChatSession.user_id == owner)) is None
            assert await db.scalar(select(ApprovalRequest.id).where(ApprovalRequest.user_id == owner)) is None
        finally:
            await db.execute(delete(UserAccount).where(UserAccount.id == owner))
            await db.commit()
    if scenario == "cancel":
        fetch.assert_not_awaited()
        return
    if scenario == "error":
        assert events[-1]["error"]["code"] == "agent.emptyResponse"
        fetch.assert_not_awaited()
        return
    assert events == [
        {"step": "loading_sources"},
        {"step": "revising"},
        *([{"step": "search_mail"}, {"step": "revising"}] if scenario == "research" else []),
        {
            "result": {
                "text": "Hi there, thanks!",
                "styleApplied": True,
                "researchIncomplete": policy == ToolExecutionPolicy.ASK,
            }
        },
    ]
    assert fetch.await_count == int(scenario == "research" and policy == ToolExecutionPolicy.AUTO)

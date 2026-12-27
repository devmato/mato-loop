import json
from datetime import UTC, datetime
from itertools import pairwise
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

import mato_loop_backend.tools.discovery as discovery_module
from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.agent.turn_tools import select_turn_tools
from mato_loop_backend.integrations.mcp.adapter import mcp_model_tool_name
from mato_loop_backend.integrations.registry import effective_execution_integration_settings
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ContextSummary,
    Message,
    MessageAttachment,
    WebSearchPolicy,
)
from mato_loop_backend.providers.base import ProviderRequest, ProviderResult, ToolCall
from mato_loop_backend.providers.openai_compatible import _chat_body, _responses_body
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.effective import integration_tool_loading
from mato_loop_backend.settings.models import (
    GENERAL_PROFILE_ID,
    AgentProfile,
    AiSettings,
    IntegrationInstance,
    IntegrationPermissions,
    IntegrationSettings,
    ModelConfig,
    ToolSettings,
    build_profile,
    general_profile,
    plan_profile,
)
from mato_loop_backend.tools.catalog import tool_registry
from mato_loop_backend.tools.contracts import ToolResult
from mato_loop_backend.tools.discovery import (
    SearchToolsArguments,
    offer_integration_tools,
)


def calendar(name="Calendar"):
    return IntegrationInstance(name=name, integration_type="calendar", adapter_type="caldav",
                               config={"base_url": "https://calendar.example.test", "username": "owner"})


def offer(instances, profile, records=(), *, defer_builtins=False, memory=False, dispatch_targets=None, default_task_list=None):
    settings = IntegrationSettings(instances=instances)
    tools = ToolSettings(default_task_list=default_task_list)
    tools._agent_profile = profile
    effective = tool_registry.effective(settings, tool_settings=tools, memory_enabled=memory, memory_write_enabled=memory)
    return offer_integration_tools(
        effective, settings, profile, list(records), defer_builtins=defer_builtins,
        dispatch_targets=dispatch_targets,
    )


def discovery(result):
    return Message(id=uuid4(), role="tool", provider_data={"_matoloop": {
        "toolName": "search_tools", **result.metadata,
    }})


@pytest.mark.parametrize("profile_mode,connection_mode,base_mode,own_mode,expected", [
    ("on_demand", None, None, None, "on_demand"),
    ("all", None, None, None, "all"),
    ("all", "on_demand", None, None, "on_demand"),
    ("on_demand", "all", "on_demand", None, "on_demand"),
    ("all", "all", "all", "on_demand", "on_demand"),
    ("on_demand", None, None, "all", "all"),
    ("native", None, None, None, "all"),
    ("native", "on_demand", None, None, "on_demand"),
    ("native", None, None, "on_demand", "on_demand"),
])
def test_loading_uses_existing_connection_and_profile_override_precedence(profile_mode, connection_mode, base_mode, own_mode, expected):
    instance = calendar()
    profile = AgentProfile(name="Agent", instructions="Task", base_profile_id=GENERAL_PROFILE_ID,
                           integration_tool_loading=profile_mode)
    instance.permissions.tool_loading = connection_mode
    instance.profile_permissions = {
        GENERAL_PROFILE_ID: IntegrationPermissions(tool_loading=base_mode),
        profile.id: IntegrationPermissions(tool_loading=own_mode),
    }
    assert integration_tool_loading(instance, profile) == expected


@pytest.mark.parametrize("kind,adapter,expected", [
    ("calendar", "caldav", "on_demand"),
    ("browser", "browser", "on_demand"),
    ("music", "sonobin", "on_demand"),
    ("mcp", "mcp_streamable_http", "on_demand"),
])
def test_general_profile_defaults_to_on_demand(kind, adapter, expected):
    instance = IntegrationInstance(name="Any name", integration_type=kind, adapter_type=adapter)
    assert integration_tool_loading(instance, general_profile()) == expected


async def test_search_reloads_persisted_tools_without_changing_initial_prefix(monkeypatch):
    words = Mock(wraps=discovery_module._words)
    monkeypatch.setattr(discovery_module, "_words", words)
    instance = calendar()
    profile = AgentProfile(name="Agent", instructions="Task")
    initial = offer([instance], profile)
    words.assert_not_called()
    assert "read" in initial.tools and "tasks_create" not in initial.tools
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=[instance])))
    result = await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="tasks_create"), context)
    words.assert_not_called()
    await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="task list"), context)
    words.reset_mock()
    await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="calendar"), context)
    assert words.call_count == 1
    record = discovery(result)
    reloaded = offer([instance], profile, [record])
    assert "tasks_create" in reloaded.tools
    assert json.dumps(reloaded.schemas()[:len(initial.tools)]) == json.dumps(initial.schemas())
    record.provider_data = json.loads(json.dumps(record.provider_data, sort_keys=True))
    assert json.dumps(offer([instance], profile, [record]).schemas()) == json.dumps(reloaded.schemas())
    other = AgentProfile(name="Other", instructions="Task")
    assert offer([instance], other, [record]).schemas() == reloaded.schemas()
    instance.profile_permissions[other.id] = IntegrationPermissions(available=False)
    assert "tasks_create" not in offer([instance], other, [record]).tools


async def test_shared_tool_schema_loads_only_pinned_accounts_and_search_rechecks_availability():
    pinned, deferred, disabled = calendar("Pinned"), calendar("Deferred"), calendar("Disabled")
    profile = AgentProfile(name="Agent", instructions="Task")
    pinned.profile_permissions[profile.id] = IntegrationPermissions(tool_loading="all")
    disabled.profile_permissions[profile.id] = IntegrationPermissions(available=False, tool_loading="all")
    initial = offer([pinned, deferred, disabled], profile)
    schema = initial.tools["tasks_create"].schema()
    assert schema["parameters"]["properties"]["integration_id"]["enum"] == [str(pinned.id)]
    assert str(disabled.id) not in json.dumps(initial.schemas())
    context = SimpleNamespace(current_integrations=AsyncMock(side_effect=[
        IntegrationSettings(instances=[pinned, deferred]), IntegrationSettings(instances=[pinned, deferred]),
        IntegrationSettings(instances=[]),
    ]))
    await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="tasks_create"), context)
    scoped = await initial.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="tasks_create", integration_id=deferred.id), context,
    )
    scoped_offer = offer([deferred, calendar("Unrelated")], profile, [discovery(scoped)])
    assert scoped_offer.tools["tasks_create"].schema()["parameters"]["properties"]["integration_id"]["enum"] == [str(deferred.id)]
    result = await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="tasks_create"), context)
    assert json.loads(result.content)["tools"] == []


async def test_dispatch_keeps_native_offer_stable_across_connection_changes():
    pinned, deferred = calendar("Pinned"), calendar("Deferred")
    profile = AgentProfile(name="Agent", instructions="Task")
    pinned.profile_permissions[profile.id] = IntegrationPermissions(tool_loading="all")
    instances = [pinned, deferred]
    initial_targets = {}
    initial = offer(instances, profile, dispatch_targets=initial_targets, default_task_list={
        "integration_id": pinned.id, "task_list_key": "tasklist:" + "a" * 32,
    })
    assert {str(pinned.id), str(deferred.id)} == set(dict(initial_targets["tasks_create"].integration_revisions))
    assert initial_targets["tasks_create"].default_arguments == {
        "integration_id": str(pinned.id), "task_list_key": "tasklist:" + "a" * 32,
    }
    assert "tasks_create" not in initial.tools
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=instances)))
    result = await initial.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="tasks_create", integration_id=deferred.id), context,
    )
    descriptor = json.loads(result.content)["tools"][0]
    assert descriptor["callVia"] == "call_tool"
    record = discovery(result)
    record.provider_data = json.loads(json.dumps(record.provider_data, sort_keys=True))
    dispatched = {}
    reloaded = offer(instances, profile, [record], dispatch_targets=dispatched)
    assert reloaded.schemas() == initial.schemas()
    assert set(dict(dispatched["tasks_create"].integration_revisions)) == {str(pinned.id), str(deferred.id)}
    assert descriptor["parameters"]["properties"]["integration_id"]["enum"] == [str(deferred.id)]
    reloaded_targets = {}
    removed = offer([], profile, [record], dispatch_targets=reloaded_targets)
    assert removed.schemas() == initial.schemas()
    assert "tasks_create" not in reloaded_targets


def test_overview_budget_prefers_complete_names_and_includes_overflow_hint():
    sources = [calendar(f'Calendar "{i}"') for i in range(31)]
    overview = discovery_module._source_guidance(sources, 700)
    assert len(overview) <= 700 and all(json.dumps(item.name) in overview for item in sources)
    short = discovery_module._source_guidance(sources, 160)
    assert len(short) <= 160 and "search_tools" in short and json.dumps(sources[0].name) in short
    assert not discovery_module._source_guidance(sources, 1)


async def test_delegated_dispatch_requires_current_ceiling_not_retained_discovery():
    instance = calendar()
    settings = IntegrationSettings(instances=[instance])
    session = ChatSession(id=uuid4(), session_type="chat", parent_session_id=uuid4())
    run = AgentRun(id=uuid4(), session_id=session.id, parent_run_id=uuid4())
    profile = general_profile()

    def select(*records, tool_names=("search_tools", "tasks_list_accounts", "change_directory", "schedule_wakeup")):
        return select_turn_tools(
            run, session, model=ModelConfig(provider_id=uuid4(), model_id="test"), ai_settings=AiSettings(),
            tool_settings=ToolSettings(), integration_settings=settings, project=None, skill_state=SimpleNamespace(catalog={}),
            active_profile=profile, ceiling={"toolNames": list(tool_names)}, delegated=True,
            memory_read_enabled=False, memory_write_enabled=False, web_fetch_enabled=False, memory_write_pending=False,
            source_review_pending=None, render_pending=False, tool_budget_exhausted=False, covered_records=list(records),
            max_integration_overview_characters=0,
        )

    initial = select()
    assert {"change_directory", "schedule_wakeup"}.isdisjoint(initial.available_names)
    assert not initial.toolset.tools["search_tools"].definition.prompt_fragments
    search = initial.toolset.tools["search_tools"].definition.handler
    found = await search(SearchToolsArguments(query="tasks_list_accounts"),
                         SimpleNamespace(current_integrations=AsyncMock(return_value=settings)))
    assert json.loads(found.content)["tools"][0]["callVia"] == "call_tool"
    compacted = select(discovery(found))
    assert set(compacted.dispatch_toolset.tools) == {"tasks_list_accounts"}
    assert [schema["name"] for schema in compacted.schemas] == ["search_tools", "call_tool"]
    restricted = select(discovery(found), tool_names=("search_tools",))
    assert restricted.schemas == compacted.schemas
    assert restricted.dispatch_toolset is None and "call_tool" not in restricted.offered_names


@pytest.mark.parametrize("profile, override, automation, expected", [
    (general_profile(), None, False, False),
    (general_profile(), True, False, True),
    (plan_profile(), None, False, True),
    (build_profile(), None, False, True),
    (build_profile(), False, False, False),
    (build_profile(), None, True, False),
])
async def test_wakeup_is_discovery_only_for_enabled_interactive_chats(profile, override, automation, expected):
    name = "schedule_wakeup"
    session = ChatSession(id=uuid4(), session_type="chat")
    settings = ToolSettings(tool_availability=profile.tool_availability)
    if override is not None:
        settings.tool_availability[name] = override
    turn = select_turn_tools(
        AgentRun(id=uuid4(), session_id=session.id, automation_origin=automation), session,
        model=ModelConfig(provider_id=uuid4(), model_id="test"), ai_settings=AiSettings(),
        tool_settings=settings, integration_settings=IntegrationSettings(), project=None, skill_state=SimpleNamespace(catalog={}),
        active_profile=profile, ceiling=None, delegated=False, memory_read_enabled=False, memory_write_enabled=False,
        web_fetch_enabled=False, memory_write_pending=False, source_review_pending=None, render_pending=False,
        tool_budget_exhausted=False,
    )
    assert name not in {schema["name"] for schema in turn.schemas} | turn.offered_names
    assert (name in turn.dispatch_toolset.tools) is expected
    search = turn.toolset.tools["search_tools"].definition.handler
    result = await search(SearchToolsArguments(query=name), None)
    assert [tool["callVia"] for tool in json.loads(result.content)["tools"] if tool["name"] == name] == (
        ["call_tool"] if expected else []
    )


@pytest.mark.parametrize("available", [True, False])
async def test_browser_discovery_respects_effective_availability(available):
    profile = AgentProfile(name="Agent", instructions="Task")
    browser = IntegrationInstance(
        name="Browser", integration_type="browser", adapter_type="browser",
        owner_id=uuid4(), execution_agent_id=uuid4(),
        profile_permissions={profile.id: IntegrationPermissions(available=available)},
    )
    initial = offer([calendar(), browser], profile)
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=[browser])))
    result = await initial.tools["search_tools"].definition.handler(SearchToolsArguments(query="browser_tabs"), context)
    assert ("browser_tabs" in result.metadata["toolDiscovery"]["tools"]) is available


@pytest.mark.parametrize("serialize", [_chat_body, _responses_body])
@pytest.mark.parametrize("name", [
    "customize_matoloop", "memory_browse", "memory_write", "request_session_permissions", "session_handoff", "project_create", "render_html",
    "get_usage",
])
async def test_builtin_search_appends_schema_and_rechecks_profile_on_replay(serialize, name):
    profile = general_profile()
    initial = offer([], profile, defer_builtins=True, memory=True)
    assert name not in initial.tools
    result = await initial.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="Tokenverbrauch" if name == "get_usage" else name), None,
    )
    assert list(result.metadata["toolDiscovery"]["tools"]) == [name]
    record = discovery(result)
    reloaded = offer([], profile, [record], defer_builtins=True, memory=True)
    messages = [{"role": "system", "content": "Stable host context"}, {"role": "user", "content": "Enable the skill"}]
    before = serialize(ProviderRequest("local-model", messages, initial.schemas(), prompt_cache_key="session"))
    after = serialize(ProviderRequest("local-model", messages, reloaded.schemas(), prompt_cache_key="session"))
    assert json.dumps(after["tools"][:-1]) == json.dumps(before["tools"])
    record.provider_data = json.loads(json.dumps(record.provider_data, sort_keys=True))
    persisted = offer([], profile, [record], defer_builtins=True, memory=True)
    assert json.dumps(serialize(ProviderRequest("local-model", messages, persisted.schemas(), prompt_cache_key="session"))) == json.dumps(after)
    assert list(reloaded.tools)[-1] == name
    profile.tool_availability[name] = False
    settings = ToolSettings(tool_availability=profile.tool_availability)
    effective = tool_registry.effective(
        IntegrationSettings(), tool_settings=settings, memory_enabled=True, memory_write_enabled=True,
    )
    restricted = offer_integration_tools(
        effective, IntegrationSettings(), profile, [record], defer_builtins=True,
    )
    assert name not in restricted.tools
    if name in {"session_handoff", "project_create"}:
        assert restricted.tools["search_tools"].schema() == initial.tools["search_tools"].schema()


@pytest.mark.parametrize("name", ["notify", "silence"])
async def test_chat_notice_discovery_only_loads_for_its_run(name):
    settings, profile, run_id = IntegrationSettings(), general_profile(), uuid4()
    effective = tool_registry.effective(settings, tool_settings=ToolSettings())

    def offer_for(current_run, *records):
        return offer_integration_tools(effective, settings, profile, list(records),
                                       defer_builtins=True, run_id=current_run)

    initial = offer_for(run_id)
    assert name not in initial.tools
    search = initial.tools["search_tools"].definition.handler
    assert name not in (await search(SearchToolsArguments(query=f"{name} tools"), None)).metadata["toolDiscovery"]["tools"]
    result = await search(SearchToolsArguments(query=name), None)
    record = discovery(result)
    record.provider_data["_matoloop"]["runId"] = str(run_id)
    assert list(offer_for(run_id, record).tools) == [*initial.tools, name]
    assert offer_for(uuid4(), record).schemas() == initial.schemas()


async def test_arcane_catalog_lists_project_creation_without_loading_schemas():
    instance = IntegrationInstance(name="Arcane", integration_type="infrastructure", adapter_type="arcane",
                                   config={"base_url": "https://arcane.example.test"}, credential_id=uuid4())
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=[instance])))
    search = offer([instance], general_profile(), dispatch_targets={}).tools["search_tools"].definition.handler
    result = await search(SearchToolsArguments(integration_name="Arcane"), context)
    page = json.loads(result.content)
    catalog = {item["name"]: item["description"] for item in page["catalog"]}
    assert (len(catalog), page["totalMatches"], page["hasMore"], "toolDiscovery" in result.metadata) == (11, 11, False, False)
    assert "Deploy" in catalog["arcane_project_deploy"] and "health" in catalog["arcane_project_status"]
    assert "Create" in catalog["arcane_project_save"] and "parameters" not in result.content
    ranked = await search(SearchToolsArguments(
        integration_name="Arcane", query="arcane_project_update arcane_project_pull update_services",
    ), context)
    matches = json.loads(ranked.content)
    assert matches["tools"][0]["name"] == "arcane_action" and matches["totalMatches"] < len(catalog)
    lookup = await search(SearchToolsArguments(integration_id=instance.id, query="arcane_project_save"), context)
    tool, = json.loads(lookup.content)["tools"]
    assert "compose_content" in tool["parameters"]["properties"]
    for name in ("arcane_project_deploy", "arcane_project_status", "arcane_action", "arcane_get"):
        lookup = await search(SearchToolsArguments(integration_id=instance.id, query=name), context)
        tool, = json.loads(lookup.content)["tools"]
        schema = tool["parameters"]
        if name.startswith("arcane_project_"):
            assert set(schema["required"]) == {"integration_id", "environment_id", "project_id"}
        else:
            assert '"up"' not in json.dumps(schema) and '"runtime"' not in json.dumps(schema)


async def test_named_connection_disambiguates_without_loading_tools():
    first, second = calendar("Calendar"), calendar("Calendar")
    initial = offer([first, second], general_profile(), defer_builtins=True)
    search = initial.tools["search_tools"].definition.handler
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=[first, second])))
    assert str(first.id) not in "\n".join(initial.prompt_fragments)
    ambiguous = await search(SearchToolsArguments(query="tasks_create", integration_name="calendar"), context)
    assert {item["id"] for item in json.loads(ambiguous.content)["ambiguousIntegrations"]} == {str(first.id), str(second.id)}
    assert "toolDiscovery" not in ambiguous.metadata
    by_topic = await search(SearchToolsArguments(query="calendar", integration_id=first.id), context)
    assert any(item["name"].startswith("calendar_") for item in json.loads(by_topic.content)["tools"])
    scoped = await search(SearchToolsArguments(query="tasks_create", integration_id=first.id), context)
    assert scoped.metadata["toolDiscovery"]["tools"]["tasks_create"] == [str(first.id)]


async def test_computer_mcp_catalog_is_searchable_only_on_bound_computer():
    local = IntegrationInstance(
        name="SolidCraft", integration_type="mcp", adapter_type="mcp_stdio",
        execution_agent_id=uuid4(), config={
            "executable": "/usr/bin/solidcraft-cli", "workingDirectory": "/work", "args": ["mcp"],
            "tools": [{"name": "create_model", "input_schema": {"type": "object"}}],
        },
    )
    settings = IntegrationSettings(instances=[local], adapter_availability={"mcp_streamable_http": "full"})
    operations = {"integration.mcp.call", "cache.export"}
    profile = AgentProfile(name="Agent", instructions="Task", integration_tool_loading="on_demand")

    def offer_on(computer, records=()):
        eligible = effective_execution_integration_settings(settings, computer, operations)
        tool_settings = ToolSettings()
        tool_settings._agent_profile = profile
        tools = tool_registry.effective(eligible, tool_settings=tool_settings, execution_operations=operations)
        return offer_integration_tools(tools, eligible, profile, list(records))

    initial = offer_on(local.execution_agent_id)
    assert not any(fragment.startswith("Integration catalog") for fragment in initial.prompt_fragments)
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=settings))
    result = await initial.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="create model", integration_id=local.id), context,
    )
    assert json.loads(result.content)["tools"][0]["integrations"][0]["transport"] == "computer-stdio"
    reloaded = offer_on(local.execution_agent_id, [discovery(result)])
    name = mcp_model_tool_name(local.id, "create_model", local.name)
    assert name in reloaded.tools
    assert not any(fragment.startswith("Integration catalog") for fragment in reloaded.prompt_fragments)
    assert reloaded.schemas()[:len(initial.tools)] == initial.schemas()
    other = offer_on(uuid4(), [discovery(result)])
    assert "SolidCraft" not in "\n".join(other.prompt_fragments) and name not in other.tools


def test_context_pressure_expires_older_discoveries_not_the_latest():
    instance = calendar()
    profile = AgentProfile(name="Agent", instructions="Task")
    records = [Message(id=uuid4(), role="tool", provider_data={"_matoloop": {"toolName": "search_tools", "toolDiscovery": {
        "profileId": str(profile.id), "tools": {name: [str(instance.id)]},
    }}}) for name in ("calendar_query_events", "tasks_create")]
    assert ContextManager.expire_discoveries(records)
    offered = offer([instance], profile, records)
    assert "calendar_query_events" not in offered.tools and "tasks_create" in offered.tools


def test_all_mode_can_defer_one_connection_and_disabled_connections_stay_excluded():
    instance = calendar()
    profile = AgentProfile(name="Agent", instructions="Task", integration_tool_loading="all")
    assert "tasks_create" in offer([instance], profile).tools
    instance.profile_permissions[profile.id] = IntegrationPermissions(tool_loading="on_demand")
    assert "tasks_create" not in offer([instance], profile).tools
    instance.profile_permissions[profile.id].available = False
    assert "search_tools" not in offer([instance], profile).tools


async def test_search_prioritizes_original_mcp_names_over_verbose_neighbor_descriptions():
    instance = IntegrationInstance(name="hass", integration_type="mcp", adapter_type="mcp_streamable_http", config={
        "endpoint": "https://mcp.example.test/", "tools": [
            {"name": name, "title": "Entity tool", "description": description, "input_schema": {"type": "object"}}
            for name, description in [("ha_get_state", "Read current state."),
                *[(f"ha_other_{index}", "Home Assistant entity state attributes metadata search registry read get status") for index in range(30)]]
        ],
    })
    profile = AgentProfile(name="Agent", instructions="Task")
    offered = offer([instance], profile)
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=[instance])))
    search = offered.tools["search_tools"].definition.handler
    for query, key, size in [("ha_get_state read entity state", "tools", 5), (None, "catalog", 30)]:
        args = SearchToolsArguments(query=query, integration_id=instance.id)
        first = json.loads((await search(args, context)).content)
        assert (first["totalMatches"], first["returned"], first["hasMore"]) == (31, size, True)
        assert first[key][0]["name"] == mcp_model_tool_name(instance.id, "ha_get_state", instance.name)
        more = args.model_copy(update={"cursor": first["nextCursor"]})
        second = json.loads((await search(more, context)).content)
        assert not {t["name"] for t in first[key]} & {t["name"] for t in second[key]}
    assert second["returned"] == 1 and not second["hasMore"] and "nextCursor" not in second
    context.current_integrations.return_value = IntegrationSettings()
    assert json.loads((await search(more, context)).content)["error"]["field"] == "cursor"


async def test_search_scopes_diagnostics_to_the_requested_integration():
    debug = IntegrationInstance(name="mato-loop Debug", integration_type="mcp", adapter_type="mcp_streamable_http", config={
        "endpoint": "https://debug.example.test/mcp", "tools": [
            {"name": "get_diagnostics", "description": "List durable diagnostic events.", "input_schema": {"type": "object"}},
        ],
    })
    sonobin = IntegrationInstance(name="SonoBin", integration_type="music", adapter_type="sonobin", config={
        "endpoint": "https://music.example.test/mcp/", "tools": [
            {"name": "get_diagnostics_overview", "description": "Get live runtime, storage, database, worker, performance diagnostics.",
             "input_schema": {"type": "object"}},
        ],
    })
    instances = [debug, sonobin]
    context = SimpleNamespace(current_integrations=AsyncMock(return_value=IntegrationSettings(instances=instances)))
    offered = offer(instances, AgentProfile(name="Agent", instructions="Task"))
    result = await offered.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="performance diagnostics runtime", integration_id=debug.id), context,
    )
    assert [item["integrations"] for item in json.loads(result.content)["tools"]] == [
        [{"id": str(debug.id), "name": debug.name, "type": "mcp"}],
    ]
    unknown = await offered.tools["search_tools"].definition.handler(
        SearchToolsArguments(query="diagnostics", integration_id=uuid4()), context,
    )
    assert json.loads(unknown.content)["tools"] == []


def test_unidentified_mcp_discovery_requires_a_new_search():
    instance = IntegrationInstance(name="Debug", integration_type="mcp", adapter_type="mcp_streamable_http", config={
        "endpoint": "https://debug.example.test/mcp", "tools": [
            {"name": "get_diagnostics", "input_schema": {"type": "object"}},
        ],
    })
    legacy = mcp_model_tool_name(instance.id, "get_diagnostics")
    record = Message(id=uuid4(), role="tool", provider_data={"_matoloop": {
        "toolName": "search_tools", "toolDiscovery": {"tools": {legacy: [str(instance.id)]}},
    }})
    profile = AgentProfile(name="Agent", instructions="Task")
    name = mcp_model_tool_name(instance.id, "get_diagnostics", instance.name)
    assert name not in offer([instance], profile, [record]).tools


async def test_automation_keeps_chat_wire_schemas_but_rejects_shell_job_tools(monkeypatch, skill_library):
    from runtime_helpers import _runtime_setup, _tool_messages

    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(content="Ready."),
        ProviderResult(tool_calls=[ToolCall("wait", "end_turn", {})]),
        ProviderResult(tool_calls=[
            ToolCall("list", "shell_job", {"action": "list"}),
            ToolCall("dispatch-list", "call_tool", {"name": "shell_job", "arguments": {"action": "list"}}),
            ToolCall("dispatch-wait", "call_tool", {"name": "end_turn", "arguments": {}}),
        ]),
        ProviderResult(content="Done."),
    ])
    db.get.return_value.session_type = "chat"
    await AgentRuntime._execute_loop(db, run)
    await AgentRuntime._execute_loop(db, AgentRun(
        id=uuid4(), session_id=run.session_id, status="running", agent_profile_id=run.agent_profile_id, automation_origin=True,
    ))

    assert {"shell_job", "end_turn"} <= {tool["name"] for tool in requests[0]["tools"]}
    for serialize in (_chat_body, _responses_body):
        assert len({json.dumps(serialize(item["prepared_request"].request)["tools"]) for item in requests}) == 1
    assert [json.loads(item.content)["error"]["code"] for item in _tool_messages(db)] == ["tool.unavailable"] * 4


async def test_runtime_persists_search_results_before_offering_discovered_tools(monkeypatch, skill_library):
    from runtime_helpers import _runtime_setup

    instance = IntegrationInstance(name="Desk", integration_type="mcp", adapter_type="mcp_streamable_http", config={
        "endpoint": "https://mcp.example.test/", "tools": [{"name": "get_ticket", "description": "Read ticket details.",
        "input_schema": {"type": "object", "properties": {"ticket_id": {"type": "integer"}}, "required": ["ticket_id"]}}],
    })
    name = mcp_model_tool_name(instance.id, "get_ticket", instance.name)
    execute = tool_registry._execute_definition
    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(tool_calls=[ToolCall("catalog", "search_tools", {"integration_name": "Desk"})]),
        ProviderResult(tool_calls=[ToolCall("find", "search_tools", {"query": "get_ticket"})]),
        ProviderResult(tool_calls=[ToolCall("read", "call_tool", {"name": name, "arguments": {"ticket_id": 4711}})]),
        ProviderResult(content="Done", finish_reason="stop"),
        ProviderResult(content="Ready."),
    ], integration_settings=IntegrationSettings(instances=[instance]), integration_tool_loading="on_demand", search_policy=WebSearchPolicy.AVAILABLE)
    records = await AgentRuntime._records(db, run.session_id)

    def add(item):
        if isinstance(item, Message):
            item.id, item.created_at = uuid4(), datetime.now(UTC)
            records.append(item)

    async def execute_call(call, context, tool):
        if call.name == "search_tools":
            return await execute(call, context, tool)
        assert call.name == name and call.arguments == {"ticket_id": 4711}
        assert any(name in item.provider_data.get("_matoloop", {}).get("toolDiscovery", {}).get("tools", {})
                   for item in records if item.role == "tool" and item.provider_data)
        return ToolResult.json({"ticket": 4711})

    db.add.side_effect = add
    db.scalar.side_effect = lambda statement: (
        None if statement.column_descriptions[0]["entity"] is ContextSummary
        else False if "delete_at" in str(statement)
        else True
    )
    monkeypatch.setattr(tool_registry, "_execute_definition", execute_call)
    await AgentRuntime._execute_loop(db, run)
    for record in records:
        record.provider_data = json.loads(json.dumps(record.provider_data, sort_keys=True))
    add(Message(session_id=run.session_id, role="user", content="Continue."))
    await AgentRuntime._execute_loop(db, AgentRun(id=uuid4(), session_id=run.session_id, status="running",
                                                 agent_profile_id=run.agent_profile_id))
    for serialize, key in ((_chat_body, "messages"), (_responses_body, "input")):
        bodies = [serialize(request["prepared_request"].request) for request in requests]
        for before, after in pairwise(bodies):
            assert json.dumps({**after, key: after[key][:len(before[key])]}) == json.dumps(before)
    initial = json.dumps(requests[0]["messages"])
    assert "Desk" in initial and "get_ticket" not in initial and "Read ticket details" not in initial
    assert "Read ticket details" in json.dumps(requests[1]["messages"]) and "ticket_id" not in json.dumps(requests[1]["messages"])
    assert all(request["tools"] == requests[0]["tools"] for request in requests)
    assert name not in {tool["name"] for tool in requests[0]["tools"]}
    assert any(item.role == "tool" and item.tool_call_id == "read" and json.loads(item.content) == {"ticket": 4711}
               for item in records)


async def test_chat_dispatch_still_executes_when_summary_covers_discovery(monkeypatch, skill_library):
    from runtime_helpers import _runtime_setup

    instance = IntegrationInstance(name="SonoBin", integration_type="mcp", adapter_type="mcp_streamable_http", config={
        "endpoint": "https://mcp.example.test/", "tools": [{"name": "job_status", "input_schema": {"type": "object"}}],
    })
    name = mcp_model_tool_name(instance.id, "job_status", instance.name)
    execute = tool_registry._execute_definition
    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(tool_calls=[ToolCall("find", "search_tools", {"query": "job_status"})]),
        ProviderResult(tool_calls=[ToolCall("read", "call_tool", {"name": name, "arguments": {}})]),
        ProviderResult(content="Done", finish_reason="stop"),
    ], integration_settings=IntegrationSettings(instances=[instance]), integration_tool_loading="on_demand")
    db.get.return_value.session_type = "chat"
    records = await AgentRuntime._records(db, run.session_id)
    summary = None

    def add(item):
        nonlocal summary
        if isinstance(item, Message):
            item.id, item.created_at = uuid4(), datetime.now(UTC)
            records.append(item)
            if item.tool_call_id == "find":
                summary = ContextSummary(covered_through_message_id=item.id, content="Discovery completed.")

    async def execute_call(call, context, tool):
        if call.name == name:
            return ToolResult.json({"status": "completed"})
        return await execute(call, context, tool)

    db.add.side_effect = add
    db.scalar.side_effect = lambda stmt: (
        summary if stmt.column_descriptions[0]["entity"] is ContextSummary else "delete_at" not in str(stmt)
    )
    monkeypatch.setattr(tool_registry, "_execute_definition", execute_call)
    await AgentRuntime._execute_loop(db, run)
    assert '"status": "completed"' in next(m for m in records if m.tool_call_id == "read").content
    assert all(req["tools"] == requests[0]["tools"] for req in requests)


@pytest.mark.usefixtures("skill_library")
@pytest.mark.parametrize("uploaded", [False, True])
async def test_runtime_accepts_direct_session_read_with_or_without_upload(monkeypatch, uploaded):
    from runtime_helpers import _runtime_setup, _tool_messages

    execute = tool_registry._execute_definition
    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(tool_calls=[ToolCall("read", "session_read", {"limit": 1})]),
        ProviderResult(content="OK", finish_reason="stop"),
    ], search_policy=WebSearchPolicy.DISABLED, user_content="Call session_read once and reply OK.")
    session = db.get.return_value
    session.session_type = "chat"
    records = await AgentRuntime._records(db, run.session_id)
    if uploaded:
        records[0].attachments = [MessageAttachment(
            id=uuid4(), kind="text", mime_type="text/plain", filename="probe.txt", file_path="probe.txt",
            file_root_id=session.id, file_id=uuid4(), file_revision=1,
        )]
        monkeypatch.setattr(AttachmentService, "read_derived_text", lambda *a, **kw: "Synthetic upload evidence")
        monkeypatch.setattr(AttachmentService, "revision_path", Mock())

    def add(item):
        if isinstance(item, Message):
            item.id, item.created_at = uuid4(), datetime.now(UTC)
            records.append(item)

    db.add.side_effect = add
    def scalar(statement):
        column = statement.column_descriptions[0]
        if column["entity"] is ContextSummary:
            return None
        if column["entity"] is ChatSession:
            return False if "delete_at" in str(statement) else session
        return True

    db.scalar.side_effect = scalar
    db.scalars.side_effect = lambda stmt: Mock(all=lambda: records if "FROM messages" in str(stmt) else [])
    monkeypatch.setattr(tool_registry, "_execute_definition", execute)
    await AgentRuntime._execute_loop(db, run)

    assert "session_read" in {tool["name"] for tool in requests[0]["tools"]}
    assert ("Synthetic upload evidence" in json.dumps(requests[0]["messages"])) is uploaded
    assert [(m.provider_data["_matoloop"]["toolName"], m.error_code) for m in _tool_messages(db)] == [
        ("session_read", None),
    ]


async def test_runtime_describes_default_calendar_without_exposing_its_key(monkeypatch, skill_library):
    from runtime_helpers import _runtime_setup

    instance = calendar()
    key = f"calendar:{'a' * 32}"
    execute = tool_registry._execute_definition
    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(tool_calls=[ToolCall("find", "search_tools", {"query": "calendar_query_events"})]),
        ProviderResult(tool_calls=[ToolCall("next", "search_tools", {"query": "calendar_list_calendars"})]),
        ProviderResult(content="Done", finish_reason="stop"),
    ], integration_settings=IntegrationSettings(instances=[instance]), integration_tool_loading="on_demand")
    db.get.return_value.session_type = "chat"
    records = await AgentRuntime._records(db, run.session_id)
    load = SettingsStore.load

    async def with_calendar(*args, **kwargs):
        value = await load(*args, **kwargs)
        if isinstance(value, ToolSettings):
            value.default_calendar = ToolSettings.model_validate({
                "defaultCalendar": {"integrationId": str(instance.id), "calendarKey": key},
            }).default_calendar
        return value

    def add(item):
        if isinstance(item, Message):
            item.id, item.created_at = uuid4(), datetime.now(UTC)
            records.append(item)

    db.add.side_effect = add
    db.scalar.side_effect = lambda statement: (
        None if statement.column_descriptions[0]["entity"] is ContextSummary else "delete_at" not in str(statement)
    )
    monkeypatch.setattr(SettingsStore, "load", with_calendar)
    monkeypatch.setattr(tool_registry, "_execute_definition", execute)
    await AgentRuntime._execute_loop(db, run)

    for serialize, history in ((_chat_body, "messages"), (_responses_body, "input")):
        initial, before, after = [serialize(request["prepared_request"].request) for request in requests]
        guidance = "omit both integration_id and calendar_key"
        assert guidance not in json.dumps(initial) and guidance in json.dumps(before)
        assert key not in json.dumps(after)
        assert json.dumps({**after, history: after[history][:len(before[history])]}) == json.dumps(before)


async def test_youtube_research_discovers_transcript_tool(monkeypatch, skill_library):
    from runtime_helpers import _runtime_setup

    execute = tool_registry._execute_definition
    url = "https://www.youtube.com/watch?v=evalRoles01"
    db, run, requests, _, _ = await _runtime_setup(monkeypatch, [
        ProviderResult(tool_calls=[ToolCall("video", "web_search", {"query": "Waldkompass neue Folge"})]),
        ProviderResult(tool_calls=[ToolCall("stale", "fetch_transcript", {"url": url})]),
        ProviderResult(tool_calls=[ToolCall("find", "search_tools", {"query": "fetch_transcript"})]),
        ProviderResult(tool_calls=[ToolCall("captions", "call_tool", {
            "name": "fetch_transcript", "arguments": {"url": url},
        })]),
        ProviderResult(content="Fertig", finish_reason="stop"),
    ], user_content="Finde die neueste YouTube-Folge von Waldkompass und kläre, welchen Ort sie erwähnen.")
    db.get.return_value.session_type = "chat"
    records = await AgentRuntime._records(db, run.session_id)

    def add(item):
        if isinstance(item, Message):
            item.id, item.created_at = uuid4(), datetime.now(UTC)
            records.append(item)

    async def execute_call(call, context, tool):
        if call.name == "web_search":
            return ToolResult.json([{"title": "Waldkompass – Neue Folge", "url": url}])
        if call.name == "fetch_transcript":
            return ToolResult.json({"sourceUrl": call.arguments["url"], "content": "Wir sind am Erlenpfad."})
        return await execute(call, context, tool)

    db.add.side_effect = add
    monkeypatch.setattr(tool_registry, "_execute_definition", execute_call)
    await AgentRuntime._execute_loop(db, run)

    before = {tool["name"]: tool for tool in requests[0]["tools"]}
    assert all(json.dumps(req["tools"]) == json.dumps(requests[0]["tools"]) for req in requests[1:])
    assert "call_tool" in before and "fetch_transcript" not in before
    assert "Find fetch_transcript" in before["search_tools"]["description"]
    assert [
        any("Already loaded tools." in (message.get("content") or "")
            and "fetch_transcript(url: string" in message["content"] for message in request["messages"])
        for request in requests
    ] == [False, False, False, True, True]
    rejected = next(msg for msg in requests[2]["messages"] if msg.get("tool_call_id") == "stale")
    assert 'Call call_tool with name "fetch_transcript"' in json.loads(rejected["content"])["error"]["params"]["hint"]
    assert "Erlenpfad" in requests[-1]["messages"][-1]["content"]
    assert any(call["name"] == "fetch_transcript" for item in records for call in item.tool_calls or [])
    replay = ContextManager.project_fixture("System", records)
    assert [call for msg in replay for call in msg.get("tool_calls") or [] if call["id"] == "captions"] == [
        {"id": "captions", "name": "call_tool", "arguments": {"name": "fetch_transcript", "arguments": {"url": url}}},
    ]

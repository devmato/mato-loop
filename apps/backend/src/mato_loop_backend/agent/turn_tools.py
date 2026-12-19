from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.media_prompt_profiles import with_media_prompt_profiles
from mato_loop_backend.agent.noninteractive import NoninteractiveRun
from mato_loop_backend.agent.projection import estimate_tokens
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.execution import ExecutionClient
from mato_loop_backend.integrations.openscad.adapter import OPENSCAD_TOOL
from mato_loop_backend.integrations.registry import effective_execution_integration_settings
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project, WebSearchPolicy
from mato_loop_backend.providers.media import available_media_capabilities
from mato_loop_backend.settings import AiSettings, IntegrationSettings, ToolSettings
from mato_loop_backend.settings.models import (
    PLAN_PROFILE_ID,
    AgentProfile,
    ModelConfig,
)
from mato_loop_backend.skills import RunSkillState
from mato_loop_backend.tools.catalog import (
    PROJECT_CODING_TOOL_NAMES,
    effective_tool_capabilities,
    tool_registry,
)
from mato_loop_backend.tools.discovery import (
    DISPATCH_TOOL,
    NOTICE_TOOLS,
    offer_integration_tools,
    restrict_delegated_roots,
)
from mato_loop_backend.tools.interaction import END_TURN
from mato_loop_backend.tools.registry import BoundTool, EffectiveToolSet
from mato_loop_backend.web.providers import provider_key as webfetch_provider_key

# Native contracts are stable across readiness, permissions and required workflows.
# Optional built-ins and integrations are exposed through the live dispatch catalog.
_CHAT_CORE = frozenset({
    "search_tools", "question", "task", "todo_write", "read", "glob", "grep", "provide_file",
    "write_file", "edit_file", "create_directory", "delete_path", "copy_path", "move_path",
    "web_search", "webfetch", "session_read", "session_tool_result_read", "context_search",
    "load_skill", "read_skill_file", "variable_read", "variable_write", "secret_input", "apply_patch",
    "get_system_info", "change_directory", "shell_run", "shell_job", "memory_write", "memory_browse",
    "render_openscad", *NOTICE_TOOLS,
})


@dataclass
class TurnTools:
    integration_settings: IntegrationSettings
    execution_client: ExecutionClient | None
    toolset: EffectiveToolSet | None
    schemas: list[dict[str, Any]]
    offered_names: set[str]
    effective_count: int
    schema_tokens: int
    inactive_groups: tuple[str, ...]
    available_names: frozenset[str]
    dispatch_toolset: EffectiveToolSet | None
    known_dispatch_toolset: EffectiveToolSet | None
    dispatch_names: frozenset[str] | None
    discoverable_dispatch_names: set[str]

    def discovered_tool_catalog(self) -> dict[str, str]:
        """List call signatures, without connection metadata or remote instructions."""
        catalog = {}
        remaining = 2_000
        for name, tool in sorted(self.known_dispatch_toolset.tools.items() if self.known_dispatch_toolset else ()):
            if name in NOTICE_TOOLS:
                continue
            schema = tool.schema()["parameters"]
            properties = schema.get("properties", {})
            if not isinstance(properties, dict) or not all(
                re.fullmatch(r"[A-Za-z0-9_-]+", key) for key in (name, *properties)
            ):
                continue
            required = schema.get("required", ())
            if not isinstance(required, (list, tuple)) or not all(
                isinstance(key, str) and key in properties for key in required
            ):
                continue
            signature = ", ".join(
                f"{key}{'' if key in required else '?'}{_catalog_type(properties[key])}"
                for key in sorted(properties, key=lambda key: (key not in required, key))
            )
            cost = len(name) + len(signature) + 12
            if cost <= min(remaining, 400):
                catalog[name] = signature
                remaining -= cost
        return catalog


def _catalog_type(schema: Any) -> str:
    if not isinstance(schema, dict):
        return ""
    types = {"string", "integer", "number", "boolean", "object", "array", "null"}
    branches = schema.get("anyOf", [schema])
    if not isinstance(branches, list) or not all(isinstance(branch, dict) for branch in branches):
        return ""
    names = [branch.get("type") for branch in branches]
    if names and all(isinstance(name, str) and name in types for name in names):
        return ": " + " | ".join(sorted(set(names)))
    return ""


def select_turn_tools(
    run: AgentRun,
    session: ChatSession,
    *,
    model: ModelConfig,
    ai_settings: AiSettings,
    tool_settings: ToolSettings,
    integration_settings: IntegrationSettings,
    project: Project | None,
    skill_state: RunSkillState,
    active_profile: AgentProfile | None,
    ceiling: dict | None,
    delegated: bool,
    memory_read_enabled: bool,
    memory_write_enabled: bool,
    web_fetch_enabled: bool,
    memory_write_pending: bool,
    source_review_pending: tuple[str, str] | None,
    render_pending: bool,
    tool_budget_exhausted: bool,
    live_voice: bool = False,
    end_turn_available: bool = False,
    remaining_tool_calls: int | None = None,
    configured_webfetch_provider: str | None = None,
    discovery_records: list[Message] | None = None,
    covered_records: list[Message] | None = None,
    noninteractive: NoninteractiveRun | None = None,
) -> TurnTools:
    if noninteractive is not None:
        integration_settings = integration_settings.model_copy(update={"instances": [
            item for item in integration_settings.instances
            if (item.integration_type, item.adapter_type) in noninteractive.integration_types
        ]})
        tools = noninteractive.restrict(
            tool_registry.effective(integration_settings, tool_settings=tool_settings)
        ) if model.supports_tools else None
        schemas = noninteractive.schemas(tools) if tools else []
        names = frozenset(tools.tools) if tools else frozenset()
        return TurnTools(
            integration_settings, None, tools, schemas, set(names) if not tool_budget_exhausted else set(),
            len(names), estimate_tokens(schemas, model.characters_per_token), (), names,
            None, None, None, set(),
        )
    capabilities = effective_tool_capabilities(
        tool_settings,
        available_media_capabilities(ai_settings, active_model_id=model.id),
    )
    if end_turn_available:
        capabilities.add("agent.end_turn")
    if project is not None and project.coding_integration_id is not None:
        capabilities.add("project.coding")
    execution_client = (
        ExecutionClient(
            run.execution_agent_id,
            frozenset(run.execution_operations or []),
            run.current_directory_snapshot,
        )
        if run.execution_agent_id is not None else None
    )
    execution_operations = (
        run_support._effective_execution_operations(run)
        if run.execution_agent_id is not None else frozenset()
    )
    fetch_provider = configured_webfetch_provider or webfetch_provider_key(integration_settings)
    integration_settings = effective_execution_integration_settings(
        integration_settings, run.execution_agent_id, execution_operations,
    )
    toolset = (
        tool_registry.effective(
            integration_settings,
            webfetch_enabled=web_fetch_enabled,
            web_search_enabled=session.web_search_policy != WebSearchPolicy.DISABLED,
            memory_enabled=memory_read_enabled,
            memory_write_enabled=memory_write_enabled,
            tool_capabilities=capabilities,
            tool_settings=tool_settings,
            execution_operations=execution_operations,
            coding_integration_id=project.coding_integration_id if project is not None else None,
        )
        if model.supports_tools else None
    )
    hide_skill_catalog_tools = (
        not skill_state.catalog
    )
    main_chat = (
        session.session_type == "chat"
        and session.parent_session_id is None
        and run.parent_run_id is None
    )
    native_names = _CHAT_CORE | ({END_TURN.name} if main_chat and not run.automation_origin else set())
    if not main_chat or run.automation_origin or delegated:
        native_names -= {"shell_job"}
    if delegated:
        native_names -= {"change_directory", "provide_file", "memory_write", "memory_browse", END_TURN.name}
    if ceiling is not None:
        native_names = (native_names & set(ceiling["toolNames"])) - {"task"}
    if toolset is not None:
        if not main_chat:
            toolset = toolset.without("select_execution_agent", *(name for name in toolset.tools if name.startswith("browser_")))
        if (not main_chat or run.automation_origin or delegated
                or (active_profile is not None and (active_profile.base_profile_id or active_profile.id) == PLAN_PROFILE_ID)):
            toolset = toolset.without("session_handoff", "project_create")
        if not main_chat or run.automation_origin or delegated:
            toolset = toolset.without("shell_job")
        if ceiling is not None:
            toolset = toolset.only(*ceiling["toolNames"]).without("task")
        elif active_profile is None or not active_profile.can_delegate(live_voice=live_voice):
            toolset = toolset.without("task")
        if delegated:
            toolset = toolset.without(
                "provide_file", "download_file", "generate_qr_code", "generate_image",
                "edit_image", "generate_speech", "generate_audio", "save_skill",
                "edit_skill", "select_execution_agent", "change_directory", "customize_matoloop",
            )
            if execution_client is None:
                toolset = toolset.without(
                    "read", "glob", "grep", "write_file", "edit_file",
                    "create_directory", "delete_path", "copy_path", "move_path",
                    "read_qr_code",
                )
    if toolset is not None:
        if hide_skill_catalog_tools:
            toolset = toolset.without("load_skill", "edit_skill")
        if "load_skill" not in toolset.tools:
            toolset = toolset.without("read_skill_file")
    if (project is None or project.coding_integration_id is None) and toolset is not None:
        toolset = toolset.without(*PROJECT_CODING_TOOL_NAMES)
    available_names = frozenset(toolset.tools if toolset else ())
    dispatched: dict[str, BoundTool] = {}
    known_dispatch: dict[str, BoundTool] = {}
    discoverable_dispatch_names: set[str] = set()
    if toolset is not None and "search_tools" in available_names:
        required_names = frozenset({"render_openscad"})
        if run.automation_origin:
            required_names |= NOTICE_TOOLS
        if memory_write_pending:
            required_names |= {"memory_write", "memory_browse"}
        toolset = offer_integration_tools(
            toolset, integration_settings, active_profile, discovery_records or [],
            required_names=required_names, defer_builtins=main_chat, run_id=run.id,
            dispatch_targets=dispatched,
            discoverable_dispatch_names=discoverable_dispatch_names,
            known_dispatch_tools=known_dispatch,
            covered_records=covered_records or (),
            delegated=delegated,
            native_names=native_names,
        )
    if toolset is not None:
        toolset = toolset.only(*native_names)
    dispatch_names = (frozenset(dispatched.keys() | toolset.tools.keys())
                      if toolset is not None and "search_tools" in toolset.tools else None)
    if memory_write_pending and toolset is not None:
        toolset = toolset.only("context_search", "memory_browse", "memory_write")
    elif source_review_pending is not None and toolset is not None:
        toolset = toolset.only("read")
    effective_count = len(toolset.tools) if toolset else 0
    if toolset is not None:
        toolset = with_media_prompt_profiles(toolset, ai_settings, active_model_id=model.id)
    inactive_groups = tool_registry.inactive_capability_groups(
        integration_settings,
        available_names | {END_TURN.name}
        | ({"load_skill", "edit_skill", "read_skill_file"} if hide_skill_catalog_tools else set()),
        webfetch_enabled=web_fetch_enabled,
        web_search_enabled=session.web_search_policy != WebSearchPolicy.DISABLED,
        memory_enabled=memory_read_enabled,
        memory_write_enabled=memory_write_enabled,
        tool_capabilities=capabilities,
        tool_settings=tool_settings,
        execution_operations=execution_operations,
        browser_setup_relevant=(
            main_chat and model.supports_tools
            and (ceiling is None or "browser_tabs" in ceiling["toolNames"])
        ),
    )
    if remaining_tool_calls == 1 and toolset is not None:
        toolset = toolset.without("secret_input")
    has_dispatch = not tool_budget_exhausted and toolset is not None and "search_tools" in toolset.tools
    dispatch_toolset = None
    known_dispatch_toolset = None
    if has_dispatch:
        dispatch_toolset = with_media_prompt_profiles(
            EffectiveToolSet(toolset.registry, dispatched), ai_settings, active_model_id=model.id,
        )
        known_dispatch_toolset = with_media_prompt_profiles(
            EffectiveToolSet(toolset.registry, known_dispatch).only(*known_dispatch), ai_settings, active_model_id=model.id,
        )
    offered_names = set(toolset.tools if toolset else ())
    if has_dispatch:
        offered_names.add(DISPATCH_TOOL.name)
    schemas = []
    if model.supports_tools:
        # A configured web provider can define a different argument contract;
        # readiness, profile availability and runtime workflows cannot.
        schemas = tool_registry.native_schemas(
            native_names, search_provider=tool_settings.web_search.primary_provider,
            fetch_provider=fetch_provider,
        )
        if OPENSCAD_TOOL.name in native_names:
            schemas.append(tool_registry.contribution_schema(OPENSCAD_TOOL))
        if "search_tools" in native_names:
            schemas.append(DISPATCH_TOOL.schema())
    if delegated:
        for schema in schemas:
            restrict_delegated_roots(schema["parameters"])
    schema_tokens = estimate_tokens(schemas, model.characters_per_token) if schemas else 0
    if memory_write_pending and "memory_write" not in offered_names:
        raise AgentRunError("agent.requiredMemoryWriteMissing")
    if render_pending and "render_openscad" not in offered_names:
        raise AgentRunError("agent.requiredOpenScadRenderMissing")
    if source_review_pending is not None and "read" not in offered_names:
        raise AgentRunError("agent.requiredOpenScadSourceReviewMissing")
    return TurnTools(
        integration_settings, execution_client, toolset, schemas,
        offered_names, effective_count,
        schema_tokens, inactive_groups, available_names, dispatch_toolset, known_dispatch_toolset,
        dispatch_names, discoverable_dispatch_names,
    )

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.audio_analysis import audio_analysis_available
from mato_loop_backend.agent.media_prompt_profiles import with_media_prompt_profiles
from mato_loop_backend.agent.projection import estimate_tokens
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.video_analysis import video_analysis_available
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

# Native contracts are stable across readiness, permissions and required workflows.
# Optional built-ins and integrations are exposed through the live dispatch catalog.
_MAIN_CHAT_CORE = frozenset({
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
    execution_disabled_schemas: list[dict[str, Any]]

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
    end_turn_available: bool = False,
    remaining_tool_calls: int | None = None,
    previous_tool_names: tuple[str, ...] = (),
    discovery_records: list[Message] | None = None,
    covered_records: list[Message] | None = None,
) -> TurnTools:
    capabilities = effective_tool_capabilities(
        tool_settings,
        available_media_capabilities(ai_settings, active_model_id=model.id),
        video_available=video_analysis_available(ai_settings, active_model_id=model.id),
        audio_available=audio_analysis_available(ai_settings, active_model_id=model.id),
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
    integration_settings = effective_execution_integration_settings(
        integration_settings, run.execution_agent_id, execution_operations,
    )
    execution_disabled_schemas: list[dict[str, Any]] = []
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
            execution_disabled_schemas=(
                execution_disabled_schemas if not delegated and ceiling is None
                and session.parent_session_id is None and run.parent_run_id is None else None
            ),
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
        elif active_profile is None or not active_profile.delegation_enabled:
            toolset = toolset.without("task")
        if delegated:
            toolset = toolset.without(
                "provide_file", "download_file", "generate_qr_code", "generate_image",
                "edit_image", "generate_speech", "generate_audio", "save_skill",
                "edit_skill", "select_execution_agent", "customize_matoloop",
            )
            if execution_client is None:
                toolset = toolset.without(
                    "read", "glob", "grep", "write_file", "edit_file",
                    "create_directory", "delete_path", "copy_path", "move_path",
                    "analyze_video", "analyze_audio", "transcribe_audio", "read_qr_code",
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
    dispatch = (main_chat or delegated or run.automation_origin) and "search_tools" in available_names
    if toolset is not None:
        required_names = frozenset({"render_openscad"}) if render_pending or main_chat else frozenset()
        if run.automation_origin:
            required_names |= NOTICE_TOOLS
        if memory_write_pending:
            required_names |= {"memory_write", "memory_browse"}
        toolset = offer_integration_tools(
            toolset, integration_settings, active_profile, discovery_records or [],
            required_names=required_names, defer_builtins=main_chat, run_id=run.id,
            dispatch_targets=dispatched if dispatch else None,
            discoverable_dispatch_names=discoverable_dispatch_names if dispatch else None,
            known_dispatch_tools=known_dispatch if dispatch else None,
            covered_records=covered_records or (),
            delegated=delegated,
        )
    dispatch_names = frozenset(dispatched.keys() | toolset.tools.keys()) if dispatch and toolset is not None else None
    web_schemas = {schema["name"]: schema for schema in execution_disabled_schemas if schema["name"] in {"web_search", "webfetch"}}
    if toolset is not None:
        web_schemas.update((name, tool.schema()) for name, tool in toolset.tools.items() if name in {"web_search", "webfetch"})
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
    fixed = main_chat and not delegated and ceiling is None and model.supports_tools
    if not fixed and tool_budget_exhausted and toolset is not None:
        toolset = toolset.only(*previous_tool_names)
    elif remaining_tool_calls == 1 and toolset is not None:
        toolset = toolset.without("secret_input")
    has_dispatch = dispatch and toolset is not None and "search_tools" in toolset.tools
    dispatch_toolset = None
    known_dispatch_toolset = None
    if has_dispatch and not tool_budget_exhausted:
        dispatch_toolset = with_media_prompt_profiles(
            EffectiveToolSet(toolset.registry, dispatched), ai_settings, active_model_id=model.id,
        )
        known_dispatch_toolset = with_media_prompt_profiles(
            EffectiveToolSet(toolset.registry, known_dispatch).only(*known_dispatch), ai_settings, active_model_id=model.id,
        )
    offered_names = set(toolset.tools if toolset else ())
    if has_dispatch:
        offered_names.add(DISPATCH_TOOL.name)
    if fixed:
        schemas = tool_registry.native_schemas(_MAIN_CHAT_CORE)
        # Web providers use different argument contracts. A configured provider change
        # is a deliberate schema change, not a discovery or availability update.
        schemas = [web_schemas.get(schema["name"], schema) for schema in schemas]
        schemas.extend((tool_registry.contribution_schema(OPENSCAD_TOOL), DISPATCH_TOOL.schema()))
        if END_TURN.name in offered_names:
            schemas.append(toolset.tools[END_TURN.name].schema())
        else:
            execution_disabled_schemas.append(END_TURN.schema())
    else:
        schemas = toolset.schemas() if toolset else []
        if has_dispatch:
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
        dispatch_names, discoverable_dispatch_names, execution_disabled_schemas,
    )

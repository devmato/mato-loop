from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from mato_loop_backend.agent import run_support
from mato_loop_backend.agent.audio_analysis import audio_analysis_available
from mato_loop_backend.agent.media_prompt_profiles import with_media_prompt_profiles
from mato_loop_backend.agent.projection import estimate_tokens
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.script_tools import (
    DIRECT_ONLY,
    SCRIPT_CAPABILITY,
    SCRIPT_TOOL,
    tool_call_offer,
)
from mato_loop_backend.agent.video_analysis import video_analysis_available
from mato_loop_backend.execution import ExecutionClient
from mato_loop_backend.integrations.registry import (
    effective_execution_integration_settings,
)
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project, WebSearchPolicy
from mato_loop_backend.providers.media import available_media_capabilities
from mato_loop_backend.settings import AiSettings, IntegrationSettings, ToolSettings
from mato_loop_backend.settings.models import (
    PLAN_PROFILE_ID,
    AgentProfile,
    EffectiveAgentIdentity,
    ModelConfig,
)
from mato_loop_backend.skills import RunSkillState
from mato_loop_backend.tools.catalog import (
    PROJECT_CODING_TOOL_NAMES,
    effective_tool_capabilities,
    tool_registry,
)
from mato_loop_backend.tools.discovery import DISPATCH_TOOL, NOTICE_TOOLS, offer_integration_tools
from mato_loop_backend.tools.interaction import TASK, TODO_WRITE
from mato_loop_backend.tools.registry import BoundTool, EffectiveToolSet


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
    script_names: frozenset[str]
    dispatch_toolset: EffectiveToolSet | None
    discoverable_dispatch_names: set[str]
    execution_disabled_schemas: list[dict[str, Any]]

    def discovered_tool_catalog(self) -> dict[str, str]:
        """List call signatures, without connection metadata or remote instructions."""
        catalog = {}
        remaining = 2_000
        for name, tool in sorted(self.dispatch_toolset.tools.items() if self.dispatch_toolset else ()):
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
    identity: EffectiveAgentIdentity,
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
    remaining_tool_calls: int | None = None,
    discovery_records: list[Message] | None = None,
    previous_tool_names: tuple[str, ...] = (),
) -> TurnTools:
    capabilities = effective_tool_capabilities(
        tool_settings,
        available_media_capabilities(ai_settings, active_model_id=model.id),
        video_available=video_analysis_available(ai_settings, active_model_id=model.id),
        audio_available=audio_analysis_available(ai_settings, active_model_id=model.id),
        identity_update_available=(
            identity.personal_display_name_enabled or identity.persona_editable
        ),
    )
    if project is not None and project.coding_integration_id is not None:
        capabilities.add("project.coding")
    if model.scripted_tools_enabled and not delegated:
        capabilities.add(SCRIPT_CAPABILITY)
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
    if hide_skill_catalog_tools and toolset is not None:
        toolset = toolset.without("load_skill", "edit_skill")
    if (project is None or project.coding_integration_id is None) and toolset is not None:
        toolset = toolset.without(*PROJECT_CODING_TOOL_NAMES)
    wrapper = toolset.tools.get(SCRIPT_TOOL) if toolset is not None else None
    available_names = frozenset(toolset.tools if toolset else ())
    dispatched: dict[str, BoundTool] = {}
    discoverable_dispatch_names: set[str] = set()
    dispatch = main_chat and "search_tools" in available_names
    if toolset is not None:
        required_names = frozenset({"render_openscad"}) if render_pending else frozenset()
        if run.automation_origin:
            required_names |= NOTICE_TOOLS
        if memory_write_pending:
            required_names |= {"memory_write", "memory_browse"}
        toolset = offer_integration_tools(
            toolset, integration_settings, active_profile, discovery_records or [],
            required_names=required_names, defer_builtins=main_chat, run_id=run.id,
            dispatch_targets=dispatched if dispatch else None,
            discoverable_dispatch_names=discoverable_dispatch_names if dispatch else None,
        )
    if memory_write_pending and toolset is not None:
        toolset = toolset.only("context_search", "memory_browse", "memory_write")
    elif source_review_pending is not None and toolset is not None:
        toolset = toolset.only("read")
    effective_count = len(toolset.tools) if toolset else 0
    if toolset is not None:
        toolset = with_media_prompt_profiles(toolset, ai_settings, active_model_id=model.id)
    inactive_groups = tool_registry.inactive_capability_groups(
        integration_settings,
        available_names
        | ({"load_skill", "edit_skill"} if hide_skill_catalog_tools else set()),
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
    if tool_budget_exhausted and toolset is not None:
        toolset = toolset.only(*previous_tool_names)
    elif remaining_tool_calls == 1 and toolset is not None:
        toolset = toolset.without("secret_input")
    scripted = model.scripted_tools_enabled and not delegated
    if scripted and toolset is not None and wrapper is not None and SCRIPT_TOOL not in toolset.tools:
        toolset = EffectiveToolSet(toolset.registry, {**toolset.tools, SCRIPT_TOOL: wrapper}, toolset.prompt_fragments)
    has_dispatch = dispatch and toolset is not None and "search_tools" in toolset.tools
    contracts = toolset.schemas() if toolset else []
    if has_dispatch and not scripted:
        contracts.append(DISPATCH_TOOL.schema())
    if (has_dispatch and not scripted and not delegated and not run.automation_origin and ceiling is None
            and not tool_budget_exhausted and not source_review_pending and not memory_write_pending):
        # A visible workflow contract is not an executable handler.
        contracts = [item for item in contracts if item["name"] not in {TASK.name, TODO_WRITE.name}]
        contracts.extend((TASK.schema(), TODO_WRITE.schema()))
    schemas, script_names = tool_call_offer(contracts, scripted)
    dispatch_toolset = None
    if has_dispatch:
        for schema in schemas:
            if schema["name"] == SCRIPT_TOOL:
                schema["description"] += " Also available: discovered tools marked callVia=call_tool, by their exact target name and schema."
                script_names |= frozenset(dispatched.keys() - DIRECT_ONLY)
        if scripted:
            schemas.append(DISPATCH_TOOL.schema())
        dispatch_toolset = with_media_prompt_profiles(
            EffectiveToolSet(toolset.registry, dispatched), ai_settings, active_model_id=model.id,
        )
    offered_names = {schema["name"] for schema in schemas if toolset and schema["name"] in toolset.tools}
    if has_dispatch:
        offered_names.add(DISPATCH_TOOL.name)
    logical_names = offered_names | script_names
    if toolset is not None and logical_names != toolset.tools.keys():
        toolset = toolset.without(*(toolset.tools.keys() - logical_names))
    if delegated:
        for schema in schemas:
            pending = [schema["parameters"]]
            while pending:
                value = pending.pop()
                if isinstance(value, dict):
                    enum = value.get("enum")
                    if isinstance(enum, list) and "files" in enum and "computer" in enum:
                        value["enum"] = ["computer"]
                    pending.extend(value.values())
                elif isinstance(value, list):
                    pending.extend(value)
    schema_tokens = estimate_tokens(schemas, model.characters_per_token) if schemas else 0
    if memory_write_pending and "memory_write" not in logical_names:
        raise AgentRunError("agent.requiredMemoryWriteMissing")
    if render_pending and "render_openscad" not in logical_names:
        raise AgentRunError("agent.requiredOpenScadRenderMissing")
    if source_review_pending is not None and "read" not in logical_names:
        raise AgentRunError("agent.requiredOpenScadSourceReviewMissing")
    return TurnTools(
        integration_settings, execution_client, toolset, schemas,
        offered_names, effective_count,
        schema_tokens, inactive_groups, available_names, script_names, dispatch_toolset,
        discoverable_dispatch_names, execution_disabled_schemas,
    )

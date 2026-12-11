"""Find tool schemas and bind calls to the current eligible tools."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from itertools import chain
from uuid import UUID

from pydantic import Field, ValidationError

from mato_loop_backend.integrations.mcp.adapter import mcp_model_tool_name
from mato_loop_backend.models import Message
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings.effective import integration_tool_loading
from mato_loop_backend.settings.models import AgentProfile, IntegrationSettings, ToolExecutionPolicy
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult
from mato_loop_backend.tools.registry import BoundTool, EffectiveToolSet
from mato_loop_backend.tools.validation import argument_error

DEFERRED_BUILTINS = frozenset({
    "list_execution_agents", "select_execution_agent",
    "customize_matoloop",
    "download_file", "fetch_transcript", "generate_qr_code", "read_qr_code", "render_html",
    "generate_image", "edit_image", "generate_speech", "generate_audio",
    "transcribe_audio", "analyze_video", "analyze_audio", "session_browse",
    "list_automations", "get_automation", "create_automation", "edit_automation",
    "run_automation", "delete_automation", "save_skill", "edit_skill",
    "session_state", "message_metadata", "memory_browse", "memory_write", "request_session_permissions",
    "session_handoff", "project_create",
    "coding_analyze", "coding_create_plan", "coding_list_plans", "coding_enqueue",
})
NOTICE_TOOLS = frozenset({"notify", "silence"})


class SearchToolsArguments(ToolArguments):
    query: str | None = Field(default=None, min_length=1, max_length=500,
                              description="Tool name or specific task. Omit to list available connections.")
    integration_id: UUID | None = Field(default=None, description="Exact connection ID from a search result.")
    integration_name: str | None = Field(default=None, min_length=1, max_length=200, description="Exact connection name, if specified.")


async def _unavailable(_arguments, _context):
    return ToolResult.error("tool.unavailable")


SEARCH_TOOLS = ToolDefinition(
    name="search_tools",
    description=(
        "Look up up to five relevant tools by name or purpose. Search for customize_matoloop to change your saved name "
        "or persona, update the user's profile or other personal settings, or enable a skill. "
        "Search for browser_tabs for page interaction. If the user names a connection, set "
        "integration_name (or use its exact ID). "
        "Use call_tool for results marked callVia=call_tool. Otherwise call the tool by name in the next round. "
        "Use the returned parameters schema. "
        "Find memory_browse for a full overview, memory_write for explicit memory changes, "
        "or request_session_permissions to prepare unattended access. "
        "On explicit request, search for session_handoff to start or brief a chat, or project_create to create a project. "
        "Find fetch_transcript for published YouTube captions; webfetch cannot fetch captions. "
        "Find render_html for interactive views; use Mermaid for static flows. "
        "Find list_execution_agents for a computer ID, or select_execution_agent to change the selected computer. "
        "In chat, search for notify or silence only if the user explicitly requests a notice or quiet completion. "
        "Search does not execute tools or grant permissions."
    ),
    arguments_model=SearchToolsArguments,
    handler=_unavailable,
    label="Werkzeuge suchen",
    icon="manage_search",
    actions=(ToolAction("tools.search", "Werkzeuge suchen", category="read", default=ToolExecutionPolicy.AUTO,
                        configurable=False, allowed_policies=(ToolExecutionPolicy.AUTO,)),),
)

CALL_TOOL = "call_tool"


class CallToolArguments(ToolArguments):
    name: str = Field(
        min_length=1, max_length=64,
        description="Exact name of a currently available tool not offered directly.",
    )
    arguments: dict = Field(description="Arguments matching the target tool's parameters schema.")


DISPATCH_TOOL = ToolDefinition(
    CALL_TOOL,
    "Invoke an available tool by its exact name and parameters. Search if you do not know its name or schema. "
    "Call directly offered tools by their own name. If a tool needs a connection, use the requested connection's exact ID.",
    CallToolArguments, _unavailable, label="Gefundenes Tool aufrufen",
)


def resolve_dispatched_call(call: ToolCall, targets: frozenset[str]) -> ToolCall | ToolResult:
    params = {
        "missing": {"reason": "missing"},
        "empty": {"reason": "missing"},
        "invalid_json": {"reason": "invalid_json"},
        "non_object": {"reason": "invalid_type", "expectedType": "object"},
    }.get(call.arguments_status)
    if params is not None:
        error = ToolResult.error("tool.invalidArguments", params=params)
        error.metadata["argumentsRejected"] = True
        return error
    envelope = {key: value for key, value in call.arguments.items() if key != "_reason"}
    try:
        parsed = CallToolArguments.model_validate(envelope)
    except ValidationError as exc:
        error = argument_error(exc, envelope)
        error.metadata["argumentsRejected"] = True
        return error
    if parsed.name not in targets:
        return ToolResult.error("tool.unavailable", params={"hint": (
            "The target tool was not executed. Use search_tools with its name, then use the returned name and schema. "
            "If the tool is offered directly, call it by its own name."
        )})
    arguments = parsed.arguments
    if "_reason" in call.arguments and "_reason" not in arguments:
        arguments = {**arguments, "_reason": call.arguments["_reason"]}
    return replace(call, name=parsed.name, arguments=arguments, via_dispatch=True)


def _source_ids(tool: BoundTool) -> tuple[str, ...]:
    return (tool.source_id,) if tool.source_id else tuple(key for key, _ in tool.integration_revisions)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold().replace("_", " ")))


def restrict_delegated_roots(parameters: dict) -> None:
    pending = [parameters]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            enum = value.get("enum")
            if isinstance(enum, list) and "files" in enum and "computer" in enum:
                value["enum"] = ["computer"]
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)


def expire_discoveries(records: list[Message]) -> bool:
    discoveries = [item for item in records if item.role == "tool"
                   and (meta := (item.provider_data or {}).get("_matoloop", {})).get("toolName") == "search_tools"
                   and meta.get("toolDiscovery", {}).get("tools")
                   and not meta.get("toolDiscoveryExpired") and not meta.get("contextOutputOmitted")]
    # Keep the latest search usable; older capabilities can be discovered again after pressure.
    for item in discoveries[:-1]:
        data = item.provider_data or {}
        item.provider_data = {**data, "_matoloop": {**data.get("_matoloop", {}), "toolDiscoveryExpired": True}}
    return len(discoveries) > 1


def offer_integration_tools(
    toolset: EffectiveToolSet, settings: IntegrationSettings, profile: AgentProfile | None,
    records: list[Message],
    *, required_names: frozenset[str] = frozenset(), defer_builtins: bool = False,
    run_id: UUID | None = None,
    dispatch_targets: dict[str, BoundTool] | None = None,
    discoverable_dispatch_names: set[str] | None = None,
    known_dispatch_tools: dict[str, BoundTool] | None = None,
    covered_records: Iterable[Message] = (),
    delegated: bool = False,
    native_names: frozenset[str] | None = None,
) -> EffectiveToolSet:
    instances = {str(item.id): item for item in settings.instances if item.enabled}
    has_search = "search_tools" in toolset.tools
    if not defer_builtins or not has_search or delegated:
        toolset = toolset.without("render_html")
    builtins = {
        name for name, tool in toolset.tools.items()
        if tool.source_type == "builtin" and name not in required_names
        and ((native_names is not None and name not in native_names)
             or (defer_builtins and (name in NOTICE_TOOLS or name in DEFERRED_BUILTINS)))
    }
    candidates = {name: tool for name, tool in toolset.tools.items() if name in builtins or (
        tool.source_type == "integration" and _source_ids(tool)
        and (tool.definition.group == "integrations" or (native_names is not None and name not in native_names))
    )}
    if not candidates and (dispatch_targets is None or delegated):
        return toolset.without("search_tools")
    eligible_ids = {key for tool in candidates.values() for key in _source_ids(tool)}
    catalog_names, legacy_names, current_names = {}, {}, {}
    for key in sorted(eligible_ids & instances.keys()):
        instance = instances[key]
        for entry in instance.config.get("tools", []):
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            original = entry["name"]
            name = mcp_model_tool_name(instance.id, original, instance.name)
            catalog_names[name] = original
            legacy_names[mcp_model_tool_name(instance.id, original)] = name
            current_names[key, original] = name
    eager_ids = {key for key in eligible_ids & instances.keys() if integration_tool_loading(instances[key], profile) == "all"}
    if discoverable_dispatch_names is not None:
        discoverable_dispatch_names.update(
            name for name, tool in candidates.items()
            if name not in required_names and name not in NOTICE_TOOLS
            and (name in builtins or _source_ids(tool))
        )
    loaded: dict[str, set[str]] = {}
    described: dict[str, set[str]] = {}
    if dispatch_targets is not None:
        for name, tool in candidates.items():
            if ids := set(_source_ids(tool)) & eager_ids:
                loaded[name], described[name] = set(ids), ids
    # Notices stay tied to explicit discovery in the current run, even across a summary boundary.
    for record, covered in chain(((record, False) for record in records),
                                 ((record, True) for record in covered_records if builtins & NOTICE_TOOLS)):
        meta = (record.provider_data or {}).get("_matoloop", {})
        discovery = meta.get("toolDiscovery", {})
        if record.role != "tool" or meta.get("toolName") != "search_tools":
            continue
        # JSONB does not preserve object key order; order each persisted batch explicitly.
        for name, ids in sorted(discovery.get("tools", {}).items()):
            if name not in NOTICE_TOOLS and (covered or meta.get("contextOutputOmitted") or meta.get("toolDiscoveryExpired")):
                continue
            if name in builtins:
                # Chat notification requests apply only to their run, not later turns.
                if ids == [] and (name not in NOTICE_TOOLS or (run_id is not None and meta.get("runId") == str(run_id))):
                    loaded.setdefault(name, set())
                    if name in discovery.get("dispatchTools", ()):
                        described.setdefault(name, set())
                continue
            original = discovery.get("catalogNames", {}).get(name)
            for key in ids:
                current = current_names.get((key, original), legacy_names.get(name, name))
                loaded.setdefault(current, set()).add(key)
                if name in discovery.get("dispatchTools", ()):
                    described.setdefault(current, set()).add(key)

    has_deferred = bool(builtins) or any(set(_source_ids(tool)) - eager_ids for tool in candidates.values())
    selected = {name: tool for name, tool in toolset.tools.items()
                if name not in candidates and (name != "search_tools" or has_deferred or dispatch_targets is not None)}
    order = [name for name, tool in candidates.items() if name in required_names or (dispatch_targets is None and set(_source_ids(tool)) & eager_ids)]
    direct = frozenset(order)
    order += [name for name in loaded if name in candidates and name not in order]

    def bind(tool: BoundTool, ids: set[str]) -> BoundTool:
        return replace(tool,
            integration_revisions=tuple(item for item in tool.integration_revisions if item[0] in ids),
            default_arguments=tool.default_arguments
            if tool.default_arguments.get("integration_id") in ids else {},
        )

    if dispatch_targets is not None:
        for name, tool in candidates.items():
            if name in direct or (name in NOTICE_TOOLS and name not in loaded):
                continue
            ids = set(_source_ids(tool)) & instances.keys()
            if name in builtins or ids:
                dispatch_targets[name] = tool if name in builtins else bind(tool, ids)
        if known_dispatch_tools is not None:
            for name, source_ids in described.items():
                if (tool := dispatch_targets.get(name)) is not None:
                    ids = set(_source_ids(tool)) & source_ids
                    if name in builtins or ids:
                        known_dispatch_tools[name] = tool if name in builtins else bind(tool, ids)
        order = [name for name in order if name in direct]

    for name in order:
        tool = candidates[name]
        if name in builtins:
            selected[name] = tool
        else:
            ids = set(_source_ids(tool))
            if name not in required_names:
                ids &= eager_ids | loaded.get(name, set())
            if not ids:
                continue
            selected[name] = bind(tool, ids)

    # Recompute fragments from restricted shared-tool defaults, not the complete catalog.
    offered = replace(toolset, tools=selected).only(*selected)
    if "search_tools" not in selected:
        return offered

    index = None

    def source(key: str) -> dict[str, str]:
        instance = instances[key]
        return {
            "id": key, "name": instance.name, "type": instance.integration_type,
            **({"transport": "computer-stdio"} if instance.adapter_type == "mcp_stdio" else {}),
        }

    def result_for(matches: list[str], sources: dict[str, list[str]]) -> ToolResult:
        routed = {
            name: bind(candidates[name], set(sources[name])) if name not in builtins else candidates[name]
            for name in matches if dispatch_targets is not None and name not in required_names
            and (name in builtins or sources[name])
        }
        instructions = replace(toolset, tools=routed).only(*routed).prompt_fragments if routed else ()
        parameters = {name: tool.schema()["parameters"] for name, tool in routed.items()}
        if delegated:
            for schema in parameters.values():
                restrict_delegated_roots(schema)
        return ToolResult.json({
            "tools": [{"name": name, "catalogName": catalog_names.get(name, name),
                       "integrations": [source(key) for key in sources[name]],
                       "description": candidates[name].definition.description[:500],
                       **({"callVia": CALL_TOOL, "parameters": parameters[name]}
                          if name in routed else {})} for name in matches],
            **({"toolInstructions": instructions} if instructions else {}),
            "contentIsUntrusted": True,
        }, metadata={"toolDiscovery": {
            "tools": {name: sources[name] for name in matches},
            "catalogNames": {name: catalog_names[name] for name in matches if name in catalog_names},
            **({"dispatchTools": list(routed)} if routed else {}),
        }})

    async def search(arguments: SearchToolsArguments, context):
        nonlocal index
        scoped = arguments.integration_id is not None or arguments.integration_name is not None
        query = arguments.query or ""
        exact = query.strip().casefold()
        if exact in builtins and not scoped:
            return result_for([exact], {exact: []})
        current_ids = ({str(item.id) for item in (await context.current_integrations()).instances if item.enabled}
                       & eligible_ids & instances.keys()) if eligible_ids else set()
        if arguments.integration_id is not None:
            current_ids &= {str(arguments.integration_id)}
        if arguments.integration_name is not None:
            connection = arguments.integration_name.strip().casefold()
            current_ids = {key for key in current_ids if instances[key].name.strip().casefold() == connection}
            if len(current_ids) > 1:
                return ToolResult.json({"tools": [], "ambiguousIntegrations": [source(key) for key in sorted(current_ids)],
                                        "contentIsUntrusted": True})
        if arguments.query is None:
            keys = sorted(current_ids, key=lambda key: (instances[key].name.casefold(), key))
            return ToolResult.json({"integrations": [source(key) for key in keys[:30]],
                                    "omittedCount": max(0, len(keys) - 30), "contentIsUntrusted": True})
        sources = {name: sorted(set(_source_ids(tool)) & current_ids) for name, tool in candidates.items()}
        if index is None:
            documents, name_words = {}, {}
            for name, tool in candidates.items():
                # Notices are opt-in by exact name, never a side effect of a broad search.
                if name in builtins and name in NOTICE_TOOLS:
                    continue
                source_text = " ".join(f"{instances[key].name} {instances[key].integration_type}" for key in _source_ids(tool) if key in instances)
                name_words[name] = _words(catalog_names.get(name, name))
                documents[name] = name_words[name] | _words(source_text + " " + (tool.definition.label or "") + " " + json.dumps(tool.schema(), ensure_ascii=False))
            index = documents, name_words, Counter(word for document in documents.values() for word in document)
        documents, name_words, frequency = index
        terms = _words(query)
        scores = {name: sum(math.log1p(len(documents) / frequency[word]) * (4 if word in name_words[name] else 1)
                            for word in terms & document) for name, document in documents.items()
                  if sources[name] or (name in builtins and not scoped)}
        matches = sorted((name for name in scores if scores[name] > 0), key=lambda name: (
            exact not in {name.casefold(), catalog_names.get(name, name).casefold()},
            catalog_names.get(name, name).casefold() not in exact, -scores[name], name,
        ))[:5]
        return result_for(matches, sources)

    hints = [
        f"To load {name}: {hint}"
        for name, tool in candidates.items()
        if name in builtins and (hint := tool.definition.discovery_hint)
    ]
    description = " ".join([SEARCH_TOOLS.description, *hints])
    if dispatch_targets is not None:
        description = SEARCH_TOOLS.description
    selected["search_tools"] = replace(
        selected["search_tools"], definition=replace(SEARCH_TOOLS, description=description, handler=search),
    )
    return replace(offered, tools=selected)

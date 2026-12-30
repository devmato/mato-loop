"""Author-owned configuration and management of computer-bound MCP connections."""

from __future__ import annotations

from uuid import UUID

from pydantic import Field, field_validator
from sqlalchemy import select

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.execution.client import ExecutionClient
from mato_loop_backend.execution.manager import execution_agent_connections
from mato_loop_backend.execution.protocol import (
    MAX_REQUEST_BYTES,
    MCP_MANAGE_OPERATION,
    RequestMessage,
)
from mato_loop_backend.execution.provisioning import ensure_awake, owned_computer
from mato_loop_backend.group_access import group_access, integration_agents
from mato_loop_backend.integrations.mcp.adapter import mcp_resource_key
from mato_loop_backend.integrations.mcp.client import MAX_MCP_CATALOG_BYTES, McpClientError
from mato_loop_backend.integrations.mcp.service import (
    McpIntegrationService,
    delete_connection,
    local_catalog,
)
from mato_loop_backend.integrations.mcp.stdio import (
    STDIO_CREDENTIAL_KIND,
    EnvironmentVariableRefs,
    McpCloseResult,
    McpSessionsResult,
    McpStdioBinding,
    McpStdioConfig,
    credential_environment,
    referenced_environment,
    runtime_arguments,
    runtime_json,
    stdio_arguments,
    validate_environment,
)
from mato_loop_backend.integrations.service import _load_integrations, _load_tools, _save_settings
from mato_loop_backend.models import ChatSession, ExecutionAgent
from mato_loop_backend.security import (
    delete_credential,
    store_credential,
)
from mato_loop_backend.settings import IntegrationInstance


class McpStdioRequest(McpStdioBinding):
    name: str = Field(min_length=1, max_length=160)
    transport: str = Field(pattern="^stdio$")
    execution_agent_id: UUID = Field(strict=False)
    enabled: bool = True
    environment_variable_refs: EnvironmentVariableRefs | None = Field(default=None, max_length=128)
    environment_secrets: dict[str, str] = Field(default_factory=dict)
    remove_environment_secrets: list[str] = Field(default_factory=list, max_length=128)
    # Catalogs come only from validated discovery, not configuration requests.
    tools: list = Field(default_factory=list, max_length=0)

    _env_validator = field_validator("environment_secrets")(validate_environment)


async def owned_agent(db, user_id, agent_id, *, allow_revoked=False, selecting=False):
    if selecting:
        agent = await owned_computer(db, user_id, agent_id)
    else:
        query = integration_agents(
            user_id, await group_access(db, user_id), include_revoked=allow_revoked,
        ).where(ExecutionAgent.id == agent_id)
        agent = await db.scalar(query.execution_options(populate_existing=True))
    if agent is None:
        raise ApiError(404, "executionAgent.notFound")
    return agent


async def owned_agent_states(db, user_id):
    """Include revoked owner rows for configuration cleanup, never runtime access."""
    agents = await db.scalars(integration_agents(user_id, await group_access(db, user_id), include_revoked=True))
    return {agent.id: agent.revoked_at is not None for agent in agents.all()}


def connected_client(agent_id):
    operations = execution_agent_connections.snapshot(agent_id)
    if operations is None:
        raise McpClientError("mcp.unavailable")
    return ExecutionClient(agent_id, operations)


def stdio_payload(instance):
    config = McpStdioConfig.model_validate(instance.config)
    return {
        "id": str(instance.id),
        "name": instance.name,
        "transport": "stdio",
        "adapterType": "mcp_stdio",
        "executionAgentId": str(instance.execution_agent_id),
        "enabled": instance.enabled,
        **config.model_dump(mode="json", by_alias=True, exclude={"tools", "environment_secret_names"}),
        "environmentSecretNames": config.environment_secret_names or [],
        "tools": [tool.api_payload() for tool in config.tools],
    }


async def save_stdio(db, payload, *, owner_id, user_id, integration_id=None):
    await owned_agent(db, user_id, payload.execution_agent_id, selecting=True)
    settings = await _load_integrations(db, owner_id, for_update=True)
    current = next(
        (
            item
            for item in settings.instances
            if item.id == integration_id and item.adapter_type == "mcp_stdio"
        ),
        None,
    )
    if integration_id is not None and current is None:
        raise McpClientError("mcp.notFound")
    if current is not None and current.execution_agent_id != payload.execution_agent_id:
        await owned_agent(db, user_id, current.execution_agent_id)
        await require_no_processes(current)
    instance = current or IntegrationInstance(
        name=payload.name, integration_type="mcp", adapter_type="mcp_stdio"
    )
    instance.owner_id = owner_id
    old_env_values = dict(await credential_environment(db, instance)) if current else {}
    old_config = McpStdioConfig.model_validate(instance.config) if current else None
    old_refs = old_config.environment_variable_refs if old_config else {}
    refs = payload.environment_variable_refs if payload.environment_variable_refs is not None else old_refs
    env_values = dict(old_env_values)
    for name in payload.remove_environment_secrets:
        env_values.pop(name, None)
    env_values.update(payload.environment_secrets)
    if refs.keys() & payload.environment_secrets.keys():
        raise McpClientError("mcp.configurationInvalid")
    for name in refs:
        env_values.pop(name, None)
    resolved = await referenced_environment(db, user_id, refs)
    binding_fields = set(McpStdioBinding.model_fields)
    config = McpStdioBinding.model_validate(payload.model_dump(include=binding_fields))
    discovery = RequestMessage(
        id=instance.id,
        operation="integration.mcp.discover",
        arguments=stdio_arguments(config, {**env_values, **resolved}, instance.id, instance.id),
    )
    if len(discovery.model_dump_json(by_alias=True).encode("utf-8")) > MAX_REQUEST_BYTES:
        raise McpClientError("executionAgent.requestTooLarge")
    old_credential_id = instance.credential_id
    config_data = config.model_dump(mode="json", by_alias=True)
    if refs:
        config_data["environmentVariableRefs"] = {key: str(value) for key, value in refs.items()}
    # Keep list responses on the same snapshot even if the old credential is deleted.
    config_data["environmentSecretNames"] = sorted(env_values)
    # Retain a trusted catalog only while the executable binding is unchanged.
    same_binding = (
        current
        and old_config.model_dump(include=binding_fields) == config.model_dump()
        and current.execution_agent_id == payload.execution_agent_id
        and old_env_values == env_values
        and old_refs == refs
    )
    config_data["tools"] = (
        [tool.model_dump(mode="json") for tool in old_config.tools] if same_binding else []
    )
    instance.name, instance.enabled = payload.name, payload.enabled
    instance.execution_agent_id = payload.execution_agent_id
    instance.config = config_data
    if payload.environment_secrets or payload.remove_environment_secrets or old_env_values != env_values:
        instance.credential_id = None
        if env_values:
            credential = await store_credential(
                db,
                owner_id=owner_id,
                kind=STDIO_CREDENTIAL_KIND,
                label=payload.name,
                payload={"environment": env_values},
            )
            instance.credential_id = credential.id
    if old_credential_id and instance.credential_id != old_credential_id:
        await delete_credential(db, old_credential_id, owner_id=owner_id)
    if current and (not same_binding or instance.credential_id != old_credential_id):
        await McpIntegrationService._clear_binding_policies(db, instance)
    if current is None:
        settings.instances.append(instance)
    await _save_settings(db, settings, owner_id)
    await db.commit()
    return instance


async def refresh_stdio(db, instance, user_id):
    agent = await owned_agent(db, user_id, instance.execution_agent_id, selecting=True)
    # Dedicated management session is connection-scoped, never a user's chat process.
    wire = await runtime_arguments(db, instance, instance.id, user_id=user_id)
    if not await ensure_awake(db, agent):
        raise McpClientError("mcp.unavailable")
    payload, _session = await runtime_json(
        connected_client(instance.execution_agent_id),
        "integration.mcp.discover",
        wire,
        limit=MAX_MCP_CATALOG_BYTES,
    )
    try:
        config = McpStdioConfig.model_validate({**instance.config, "tools": payload})
    except ValueError as exc:
        raise McpClientError("mcp.invalidResponse") from exc
    settings = await _load_integrations(db, instance.owner_id, for_update=True)
    current = next((item for item in settings.instances if item.id == instance.id), None)
    if current is None or current.binding_data() != instance.binding_data():
        raise McpClientError("integration.changed")
    current.owner_id = instance.owner_id
    updated = config.model_dump(mode="json", by_alias=True)
    updated["tools"] = local_catalog(updated["tools"], current.config.get("tools"))
    current.config = updated
    tools = await _load_tools(db, instance.owner_id, for_update=True)
    if McpIntegrationService._prune_tool_state(
        tools, current, {mcp_resource_key(tool.name) for tool in config.tools}
    ):
        await _save_settings(db, tools, instance.owner_id)
    await _save_settings(db, settings, instance.owner_id)
    await db.commit()
    return current


async def managed_sessions(db, instance, user_id):
    await owned_agent(db, user_id, instance.execution_agent_id)
    result = await connected_client(instance.execution_agent_id).request(
        MCP_MANAGE_OPERATION, {"action": "list"}, McpSessionsResult
    )
    sessions = [item for item in result.sessions if item.connection_id == instance.id]
    if not sessions:
        return []
    # Keep orphaned processes on the owned computer reachable after chat deletion.
    foreign_chats = set((await db.scalars(select(ChatSession.id).where(
        ChatSession.id.in_([item.session_id for item in sessions]), ChatSession.user_id != user_id,
    ))).all())
    return [item for item in sessions if item.session_id not in foreign_chats]


async def require_no_processes(instance):
    # A moved or deleted connection is no longer available for manual close.
    operations = execution_agent_connections.snapshot(instance.execution_agent_id)
    if operations is None or MCP_MANAGE_OPERATION not in operations:
        return
    result = await ExecutionClient(instance.execution_agent_id, operations).request(
        MCP_MANAGE_OPERATION, {"action": "list"}, McpSessionsResult
    )
    if any(item.connection_id == instance.id for item in result.sessions):
        raise McpClientError("mcp.activeSessions")


async def close_session(db, instance, session_id, process_id, user_id):
    sessions = await managed_sessions(db, instance, user_id)
    if not any(item.session_id == session_id for item in sessions):
        raise McpClientError("mcp.notFound")
    # The ownership check must not substitute a newer process ID for the confirmed one.
    result = await connected_client(instance.execution_agent_id).request(
        MCP_MANAGE_OPERATION,
        {
            "action": "close",
            "connectionId": str(instance.id),
            "sessionId": str(session_id),
            "processId": str(process_id),
        },
        McpCloseResult,
    )
    if not result.closed:
        raise McpClientError("integration.changed")
    return result.model_dump(mode="json", by_alias=True)


async def delete_stdio(db, instance, user_id):
    settings = await _load_integrations(db, instance.owner_id, for_update=True)
    current = next(
        (
            item
            for item in settings.instances
            if item.id == instance.id
            and item.integration_type == "mcp"
            and item.adapter_type == "mcp_stdio"
        ),
        None,
    )
    if current is None:
        raise McpClientError("mcp.notFound")
    agent = await owned_agent(db, user_id, current.execution_agent_id, allow_revoked=True)
    if getattr(agent, "revoked_at", None) is None:
        await require_no_processes(current)
    await delete_connection(db, settings, current, instance.owner_id)

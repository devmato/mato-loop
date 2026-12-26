from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.integrations.contracts import IntegrationResource
from mato_loop_backend.integrations.registry import integration_adapter
from mato_loop_backend.integrations.service import (
    IntegrationSettingsError,
    discover_integration_resources,
)
from mato_loop_backend.permissions.resolution import resolve_tool_execution_policy
from mato_loop_backend.settings import (
    IntegrationInstance,
    ToolExecutionPolicy,
    ToolSettings,
    UserToolSettings,
)
from mato_loop_backend.tools.catalog import tool_registry

logger = logging.getLogger("mato_loop_backend.api.routes.integrations")


ToolSettingsDocument = ToolSettings | UserToolSettings


async def _integration_resources(
    db: AsyncSession, instance: IntegrationInstance
) -> tuple:
    adapter = integration_adapter(instance.integration_type, instance.adapter_type)
    if adapter is None or not adapter.resource_actions:
        raise ApiError(409, "integration.resourcePoliciesUnsupported")
    if not tool_registry.integration_resource_actions(instance):
        raise ApiError(409, "integration.resourcePoliciesUnsupported")
    try:
        return await discover_integration_resources(db, instance)
    except IntegrationSettingsError as exc:
        raise ApiError(
            409 if exc.code == "integration.resourcePoliciesUnsupported" else 502,
            exc.code,
        ) from exc


def _access_payload(
    instance: IntegrationInstance,
    resources: tuple,
    tools: ToolSettings,
) -> dict:
    adapter = integration_adapter(instance.integration_type, instance.adapter_type)
    if adapter is None:
        raise ApiError(409, "integration.resourcePoliciesUnsupported")
    resource_policies = tools.permissions.resource_policies.get(str(instance.id), {})
    resource_actions = tool_registry.integration_resource_actions(instance, policy_keys=True)
    if not resource_actions:
        raise ApiError(409, "integration.resourcePoliciesUnsupported")
    capabilities = {action.capability for action in resource_actions}
    actions_by_capability = {
        action.capability: action for action in resource_actions
    }

    def supported_policy(action, policy: ToolExecutionPolicy) -> ToolExecutionPolicy:
        if policy == ToolExecutionPolicy.AUTO and policy not in action.allowed_policies:
            return ToolExecutionPolicy.ASK
        return policy

    def applicable_capabilities(resource: IntegrationResource) -> set[str]:
        return (
            set(resource.applicable_capabilities)
            if resource.applicable_capabilities is not None
            else capabilities
        )

    # One MCP policy key covers several preset defaults. Let the editor preview
    # an unsaved category without duplicating preset rules in the client.
    category_policies = {
        action.category: resolve_tool_execution_policy(
            tools, action.capability, action.default_policy(tools), integration_id=instance.id,
        ).policy.value
        for action in (*resource_actions, *adapter.resource_action_variants)
    } if adapter.resource_action_variants else {}
    actions = [
        {
            "capability": action.capability,
            "label": action.label,
            "allowedPolicies": [policy.value for policy in action.allowed_policies],
            "policy": supported_policy(
                action,
                resolve_tool_execution_policy(
                    tools,
                    action.capability,
                    action.default_policy(tools),
                    integration_id=instance.id,
                ).policy,
            ).value,
        }
        for action in resource_actions
    ]
    payload = {
        "integrationId": str(instance.id),
        "actions": actions,
        **({"categoryPolicies": category_policies} if category_policies else {}),
        "resources": [
            {
                "key": resource.key,
                "groupKey": resource.group_key,
                "label": resource.label.strip(),
                **({"toolName": resource.tool_name, "description": resource.description, "hints": list(resource.hints)} if resource.tool_name is not None else {}),
                **({"defaultCategory": resource.default_category,
                    "category": instance.permissions.resource_categories.get(resource.key, resource.default_category)}
                   if resource.default_category is not None else {}),
                "available": tools.permissions.resource_availability.get(str(instance.id), {}).get(resource.key, True),
                "hardUnavailableCapabilities": sorted(
                    resource.hard_unavailable_capabilities
                ),
                "applicableCapabilities": sorted(applicable_capabilities(resource)),
                "policies": {
                    capability: supported_policy(
                        actions_by_capability[capability],
                        policy,
                    ).value
                    for capability, policy in resource_policies.get(
                        resource.key, {}
                    ).items()
                    if capability in applicable_capabilities(resource)
                },
            }
            for resource in resources
        ],
    }
    if instance.integration_type == "calendar" and instance.adapter_type == "caldav":
        default_calendar = tools.default_calendar
        payload["defaultResourceKey"] = (
            default_calendar.calendar_key
            if default_calendar is not None
            and default_calendar.integration_id == instance.id
            and any(resource.key == default_calendar.calendar_key for resource in resources)
            else None
        )
        default_task_list = tools.default_task_list
        payload["defaultTaskListKey"] = (
            default_task_list.task_list_key
            if default_task_list is not None
            and default_task_list.integration_id == instance.id
            and any(
                resource.key == default_task_list.task_list_key
                for resource in resources
            )
            else None
        )
    return payload

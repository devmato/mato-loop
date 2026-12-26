from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mato_loop_backend.tools.registry import BoundTool

import inspect
from collections import deque
from dataclasses import replace
from traceback import walk_tb
from uuid import UUID

from jsonschema import SchemaError
from jsonschema import ValidationError as JsonSchemaValidationError
from pydantic import ValidationError
from referencing.exceptions import Unresolvable
from sqlalchemy.exc import SQLAlchemyError

from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.execution import ExecutionClientError
from mato_loop_backend.files.service import RootFileError
from mato_loop_backend.integrations.arcane.client import ArcaneError
from mato_loop_backend.integrations.contracts import IntegrationResource, remote_error_params
from mato_loop_backend.integrations.mail.client import MailError
from mato_loop_backend.integrations.microsoft365.client import Microsoft365Error
from mato_loop_backend.integrations.registry import integration_adapter
from mato_loop_backend.integrations.search import SearchIntegrationError
from mato_loop_backend.integrations.tbs_desk.client import TbsDeskError
from mato_loop_backend.media.attachments import AttachmentError
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionRequest
from mato_loop_backend.providers.base import ProviderError, ToolCall
from mato_loop_backend.providers.media import available_media_capabilities
from mato_loop_backend.security import load_credential, read_credential
from mato_loop_backend.settings import (
    AgentProfileUnavailable,
    ToolExecutionPolicy,
    load_agent_profile_tools,
    load_effective_ai,
)
from mato_loop_backend.settings.effective import filter_agent_profile_integrations
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import (
    DynamicToolArgumentsError,
    RepositoryInstructionsChanged,
    ToolArgumentsEdited,
    ToolCallSuperseded,
    ToolResult,
)
from mato_loop_backend.tools.references import InvalidToolReference, resolve_tool_references
from mato_loop_backend.tools.result_refs import protect_result
from mato_loop_backend.tools.validation import argument_error
from mato_loop_backend.web.fetch import WebFetchError


def _omitted_file_argument(tool_name: str, arguments: dict[str, Any]) -> str | None:
    fields = {
        "write_file": ("content", "protected_content"),
        "edit_file": (
            "oldString", "newString", "oldText", "newText",
            "protected_oldString", "protected_newString",
        ),
        "apply_patch": ("patchText", "patch"),
    }.get(tool_name, ())
    for field in fields:
        value = arguments.get(field)
        if (
            isinstance(value, str)
            and value.startswith(
                (
                    "[Persisted file content omitted: ",
                    "[Persisted edit text omitted: ",
                    "[Persisted patch text omitted: ",
                )
            )
        ) or (
            isinstance(value, dict)
            and value.get("redacted") is True
        ):
            return field
    return None


def _rejected_arguments(*, field: str | None = None, params: dict[str, Any] | None = None) -> ToolResult:
    result = ToolResult.error("tool.invalidArguments", field=field, params=params)
    result.metadata["argumentsRejected"] = True
    return result


async def execute_definition(
    self, call: ToolCall, context: ToolContext, tool: BoundTool, *, permissions_only: bool = False,
) -> ToolResult:
    from mato_loop_backend.tools.registry import _model_revision, _tool_available, logger
    definition = tool.definition
    context.bound_options = dict(tool.selected_options)
    if getattr(context, "result_transfers", None):
        context.result_transfers.clear()
    browser_requests: tuple[PermissionRequest, ...] = ()
    diagnostic_owner = None
    revisions = dict(tool.integration_revisions)

    def binding_unavailable() -> ToolResult:
        return ToolResult.error("tool.unavailable", field=definition.instance_argument, params={
            "reason": "connection_unavailable", "executed": False,
            "hint": "Use search_tools to check the currently offered connection and its exact ID.",
        })

    if not _tool_available(definition.name, context.tool_settings):
        return ToolResult.unavailable("tool_disabled")

    async def refresh_access() -> ToolResult | None:
        from mato_loop_backend.tools.access import profile_tool_settings

        context.tool_settings = await profile_tool_settings(context)
        if context.tool_settings._agent_profile_unavailable:
            return ToolResult.unavailable("profile_unavailable")
        if not _tool_available(definition.name, context.tool_settings):
            return ToolResult.unavailable("tool_disabled")
        return None

    async def integrations_current(ids: tuple[str, ...]) -> bool:
        current_integrations = await context.current_integrations()
        instances = {str(item.id): item for item in current_integrations.instances if item.enabled}
        for key in ids:
            expected = revisions.get(key) if revisions else tool.source_revision
            if key not in instances or _model_revision(instances[key]) != expected:
                return False
        for item in self._contributions_resolver(current_integrations).tools:
            if item.name == definition.name:
                return set(ids).issubset((*item.integration_ids, item.integration_id))
        return False

    async def resolve_resource(
        selected_id: str, resource_key: str, capabilities: set[str]
    ) -> IntegrationResource | ToolResult:
        current_integrations = await context.current_integrations()
        instance = next(
            (
                item
                for item in current_integrations.instances
                if str(item.id) == selected_id and item.enabled
            ),
            None,
        )
        if (
            instance is None
            or instance.owner_id not in (None, context.session.user_id)
            or _model_revision(instance) != context.bound_options["binding_revision"]
        ):
            return binding_unavailable()
        adapter = integration_adapter(
            instance.integration_type, instance.adapter_type
        )
        if adapter is None or adapter.resource_loader is None:
            return binding_unavailable()
        credential = None
        if instance.credential_id is not None:
            record = await load_credential(
                context.db,
                instance.credential_id,
                owner_id=instance.owner_id,
            )
            if record is None:
                return binding_unavailable()
            credential = read_credential(record)
        try:
            resources = await adapter.resources(instance, credential)
        except Exception as exc:
            logger.warning(
                "Resource discovery for integration %s failed: %s", selected_id, type(exc).__name__,
            )
            return ToolResult.error("integration.resourceDiscoveryFailed", params={
                "executed": False, "hint": "Check resource discovery before changing the reference.",
            })
        resource = next((item for item in resources if item.key == resource_key), None)
        if (
            resource is None
            or (
                resource.applicable_capabilities is not None
                and not capabilities <= resource.applicable_capabilities
            )
            or capabilities & resource.hard_unavailable_capabilities
        ):
            # Do not distinguish a hidden resource from a missing one or enumerate keys.
            field = definition.resource_argument
            spec = definition.arguments_model.model_fields.get(field) if definition.arguments_model and field else None
            return ToolResult.error("integration.resourceUnavailable", field=field, params={
                "executed": False, **({"hint": spec.description} if spec and spec.description else {}),
            })
        return resource

    if tool.source_id is not None and not await integrations_current((tool.source_id,)):
        return binding_unavailable()
    if definition.requires_memory and not context.memory_read_enabled:
        return ToolResult.unavailable("memory_read_unavailable")
    if definition.requires_memory_write and not context.memory_write_enabled:
        return ToolResult.unavailable("memory_write_unavailable")
    if definition.required_capability == "project.coding":
        if context.session.project_id is None:
            return ToolResult.unavailable("project_required")
    elif definition.required_capability is not None:
        try:
            current_settings, _profile = await load_agent_profile_tools(
                context.db,
                context.session.user_id,
                context.agent_profile_id or context.session.agent_profile_id,
                context.model_trust_level,
            )
        except AgentProfileUnavailable:
            return ToolResult.unavailable("profile_unavailable")
        from mato_loop_backend.agent.subagents import apply_delegation_ceiling

        context.tool_settings = apply_delegation_ceiling(
            current_settings, context.tool_settings._delegation_ceiling
        )
        ai_settings = await load_effective_ai(context.db, context.session.user_id)
        if self._capability_resolver is None:
            raise RuntimeError("tool registry capability resolver is not configured")
        if definition.required_capability not in self._capability_resolver(
            context.tool_settings,
            available_media_capabilities(
                ai_settings, active_model_id=context.model_id
            ),
        ):
            if definition.required_capability.startswith("media.") and self._policy_resolver is not None:
                if self._policy_resolver(context.tool_settings, definition.required_capability) == ToolExecutionPolicy.DISABLED:
                    return ToolResult.unavailable("media_disabled")
                return ToolResult.unavailable("media_model_unavailable")
            return ToolResult.unavailable("capability_unavailable")
    raw_arguments = call.arguments
    omitted_field = _omitted_file_argument(call.name, raw_arguments)
    if omitted_field is not None:
        return ToolResult.error(
            "file.omittedContent", field=omitted_field,
            params={"hint": "Reread the affected files and build fresh arguments from their current contents. "
                            "Do not reuse omitted historical content."},
        )
    if tool.default_arguments and tool.default_arguments.keys().isdisjoint(raw_arguments):
        raw_arguments = {**tool.default_arguments, **raw_arguments}
    try:
        raw_arguments = await resolve_tool_references(
            call.name,
            raw_arguments,
            context.db,
            context.session.id,
        )
    except InvalidToolReference as exc:
        return ToolResult.error("integration.staleReference", field=exc.field)
    try:
        arguments = definition.validate_arguments(raw_arguments)
    except DynamicToolArgumentsError as exc:
        return _rejected_arguments(field=exc.field, params=exc.params)
    except (SchemaError, Unresolvable):
        return ToolResult.unavailable("invalid_schema")
    except (ValidationError, JsonSchemaValidationError) as exc:
        for error in exc.errors(include_url=False, include_input=False) if isinstance(exc, ValidationError) else ():
            if error["type"] == "question_placeholder_not_allowed":
                return ToolResult.error(
                    "question.placeholderNotAllowed",
                    field=f"questions[{error['loc'][1]}].placeholder",
                )
        result = argument_error(exc, raw_arguments)
        result.metadata["argumentsRejected"] = True
        return result
    selected_integration_id = tool.source_id
    if definition.instance_argument is not None:
        try:
            selected_integration_id = str(
                UUID(str(getattr(arguments, definition.instance_argument)))
            )
        except (AttributeError, TypeError, ValueError):
            return _rejected_arguments(field=definition.instance_argument, params={"reason": "invalid_uuid"})
        if selected_integration_id not in revisions:
            return binding_unavailable()
    bound_ids = (selected_integration_id,) if selected_integration_id is not None else tuple(revisions)
    if revisions and not await integrations_current(bound_ids):
        return binding_unavailable()
    if selected_integration_id is not None:
        context.bound_options["integration_id"] = selected_integration_id
        context.bound_options["binding_revision"] = revisions.get(selected_integration_id) if revisions else tool.source_revision
    elif bound_ids:
        context.bound_options["integration_ids"] = bound_ids
    try:
        if permissions_only and definition.authorization_factory is None:
            from mato_loop_backend.tools.permissions import (
                authorize_session_requests,
                builtin_permissions,
            )

            return await authorize_session_requests(context, await builtin_permissions(arguments, context, call.name))
        if definition.actions and bound_ids:
            if definition.authorization_factory is None:
                return ToolResult.unavailable("authorization_unavailable")
            resource_key = None
            if definition.resource_argument is not None:
                resource_key = getattr(arguments, definition.resource_argument, None)
                if not isinstance(resource_key, str) or not resource_key:
                    return _rejected_arguments(field=definition.resource_argument, params={"reason": "invalid_choice"})
            if blocked := await refresh_access():
                return blocked
            requests = definition.authorization_factory(arguments, context)
            if inspect.isawaitable(requests):
                requests = await requests
            if selected_integration_id is not None:
                requests = tuple(
                    replace(
                        request,
                        policy_integration_id=(
                            UUID(selected_integration_id)
                            if request.use_integration_policy or request.policy_integration_id is not None
                            else None
                        ),
                        policy_resource_key=(
                            resource_key
                            if request.use_integration_policy
                            and definition.resource_argument is not None
                            else request.policy_resource_key
                        ),
                        policy_hard_unavailable_capabilities=frozenset(),
                    )
                    for request in requests
                )
            declared = {action.capability for action in definition.actions}
            if not definition.actions_satisfied(
                {request.capability for request in requests}
            ):
                return ToolResult.unavailable("authorization_unavailable")
            if resource_key is not None:
                if self._policy_resolver is not None and any(
                    self._policy_resolver(
                        context.tool_settings,
                        request.capability,
                        next(
                            action.default_policy(context.tool_settings)
                            for action in definition.actions
                            if action.capability == request.capability
                        ),
                        integration_id=request.policy_integration_id,
                        resource_key=request.policy_resource_key,
                    ) == ToolExecutionPolicy.DISABLED
                    for request in requests
                ):
                    return ToolResult.error("permission.denied")
                # Discover host-only metadata, never resource content, before approval.
                resource = await resolve_resource(
                    selected_integration_id, resource_key, declared
                )
                if isinstance(resource, ToolResult):
                    return resource
                requests = tuple(
                    replace(
                        request,
                        policy_hard_unavailable_capabilities=(
                            resource.hard_unavailable_capabilities
                            if request.use_integration_policy else frozenset()
                        ),
                    )
                    for request in requests
                )
            browser_requests = tuple(
                request for request in requests if request.action_kind.startswith("browser_")
            )
            if browser_requests:
                for key in tuple(context.approval_resolution):
                    if key.startswith("browser_approved:"):
                        context.approval_resolution.pop(key)
            if permissions_only:
                from mato_loop_backend.tools.permissions import authorize_session_requests

                result = await authorize_session_requests(context, requests)
                if result.is_error:
                    return result
            else:
                for request in requests:
                    if not await self.allow(context, request):
                        return ToolResult.error("permission.denied")
            if not await integrations_current(bound_ids):
                return binding_unavailable()
            if resource_key is not None:
                resource = await resolve_resource(
                    selected_integration_id, resource_key, declared
                )
                if isinstance(resource, ToolResult):
                    return resource
                context.bound_resource = resource
        if tool.source_type == "integration":
            # Aggregate handlers filter resource data using these policies after approval.
            if blocked := await refresh_access():
                return blocked
            if (definition.policy_resource_key is not None and selected_integration_id is not None
                    and not self._actions_enabled(definition, context.tool_settings, selected_integration_id)):
                return ToolResult.error("permission.denied")
            context.integration_settings = filter_agent_profile_integrations(
                await context.current_integrations(), None, allowed_ids=bound_ids
            )
            if set(bound_ids) != {str(item.id) for item in context.integration_settings.instances}:
                return binding_unavailable()
        resolved = None
        if not permissions_only and definition.has_result_inputs(arguments):
            from mato_loop_backend.integrations.mcp.result_inputs import resolve_inputs

            resolved = await resolve_inputs(context, arguments, definition.arguments_schema)
            if isinstance(resolved, ToolResult):
                return resolved
            if not bound_ids or not await integrations_current(bound_ids):
                return binding_unavailable()
        # Reference resolution and browser approvals can both wait for permission.
        # Recheck the original requests without prompting or exposing resolved inputs.
        if resolved is not None or (browser_requests and any(
            key.startswith("browser_approved:") for key in context.approval_resolution
        )):
            for request in requests:
                if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
                    return ToolResult.error("permission.denied")
        if permissions_only:
            if not bound_ids:
                return ToolResult.error("permission.preflightUnavailable")
            return ToolResult.json({"permissionsReady": True, "executed": False})
        if resolved is not None:
            try:
                arguments = definition.validate_arguments(resolved)
            except (DynamicToolArgumentsError, JsonSchemaValidationError, SchemaError, Unresolvable):
                return _rejected_arguments(params={"reason": "invalid_value"})
        if handler_started := getattr(context, "handler_started", None):
            # Serial preparation may refresh the shared ORM session during handler I/O.
            diagnostic_owner = (context.session.user_id, context.session.id)
            handler_started()
        result = await definition.handler(arguments, context)
        if tool.source_type == "integration" or result.protected_fields:
            fields = raw_arguments.get("_protect_fields", ()) if definition.supports_result_protection else ()
            result = protect_result(result, context, tuple(fields))
        if definition.releases_private_data and not result.is_error:
            result.metadata["privateIntegrationData"] = True
        return result
    except (ToolArgumentsEdited, ToolCallSuperseded, RepositoryInstructionsChanged):
        raise
    except (
        ArcaneError,
        AttachmentError,
        ExecutionClientError,
        MailError,
        Microsoft365Error,
        RootFileError,
        SearchIntegrationError,
        TbsDeskError,
        WebFetchError,
    ) as exc:
        if isinstance(exc, ExecutionClientError) and exc.code == "tool.invalidArguments":
            return _rejected_arguments(field=exc.field, params=exc.params)
        if isinstance(exc, (ArcaneError, TbsDeskError, SearchIntegrationError)):
            params = exc.params if isinstance(exc, ArcaneError) else None
            return ToolResult.error(exc.code, params=params or remote_error_params(exc.status_code))
        return ToolResult.error(
            exc.code,
            field=exc.field if isinstance(exc, (ExecutionClientError, RootFileError, MailError)) else None,
            params=exc.params if isinstance(exc, (WebFetchError, ExecutionClientError, RootFileError, MailError)) else None,
        )
    except ProviderError as exc:
        return ToolResult.error(exc.public_code, params=exc.params)
    except SQLAlchemyError:
        raise
    except Exception as exc:
        logger.error("Tool %s failed (%s)", call.name, type(exc).__name__)
        schedule_diagnostic_event(
            diagnostic_owner[0] if diagnostic_owner else context.session.user_id,
            "tool.failed", component="tool",
            session_id=diagnostic_owner[1] if diagnostic_owner else context.session.id,
            run_id=context.run_id, correlation_id=call.id,
            payload={
                "name": call.name,
                "errorCode": "tool.executionFailed",
                "exceptionClass": type(exc).__name__,
                # Keep code locations only; exception text, source and locals may contain secrets.
                "stackTrace": [
                    {
                        "module": frame.f_globals.get("__name__"),
                        "function": frame.f_code.co_name,
                        "line": line,
                    }
                    for frame, line in deque(walk_tb(exc.__traceback__), maxlen=12)
                ],
            },
        )
        return ToolResult.error("tool.executionFailed")

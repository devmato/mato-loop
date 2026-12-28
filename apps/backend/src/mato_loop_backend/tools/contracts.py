from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from jsonschema.validators import validator_for
from pydantic import BaseModel
from referencing import Registry

from mato_loop_backend.error_contract import error_payload
from mato_loop_backend.files.roots import (
    internal_file_roots,
    model_file_root_schema,
    model_file_roots,
)
from mato_loop_backend.permissions.policy import PermissionRequest
from mato_loop_backend.settings import TrustLevel
from mato_loop_backend.tools.actions import ApprovalEditField, ToolAction

if TYPE_CHECKING:
    from mato_loop_backend.media.processing import ProcessingResult
    from mato_loop_backend.tools.context import ToolContext

PERMISSION_REASON_ARGUMENT = "_reason"


MAX_DYNAMIC_ARGUMENT_BYTES = 256 * 1024


MAX_DYNAMIC_JSON_DEPTH = 64


class DynamicToolArgumentsError(ValueError):
    def __init__(self, message: str, *, field: str | None = None, params: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.params = params or {"reason": "invalid_value"}


class ToolCallSuperseded(Exception):
    """A new user instruction supersedes a tool call awaiting user input."""


class RepositoryInstructionsChanged(Exception):
    """A tool must be reconsidered after its local repository rules enter context."""

    def __init__(self, targets: dict[str, Any]) -> None:
        self.targets = targets


class ToolArgumentsEdited(Exception):
    def __init__(
        self,
        edits: tuple[tuple[tuple[str, ...], str], ...],
        approval_binding: str | None = None,
    ) -> None:
        self.edits = edits
        self.approval_binding = approval_binding


def _json_depth(value: Any, depth: int = 0) -> int:
    if depth > MAX_DYNAMIC_JSON_DEPTH:
        raise DynamicToolArgumentsError("dynamic JSON exceeds maximum depth", params={"reason": "too_deep", "maxDepth": MAX_DYNAMIC_JSON_DEPTH})
    if isinstance(value, dict):
        return max((_json_depth(item, depth + 1) for item in value.values()), default=depth)
    if isinstance(value, list):
        return max((_json_depth(item, depth + 1) for item in value), default=depth)
    return depth


@dataclass(slots=True)
class ToolAttachment:
    data: bytes
    mime_type: str
    filename: str
    kind: Literal["image", "audio", "video", "document", "file"] = "image"
    category: Literal["generated", "downloaded"] = "generated"
    presentation: Literal["result", "internal"] = "result"
    duration_ms: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    file_root_id: UUID | None = None
    file_id: UUID | None = None
    file_revision: int | None = None
    file_path: str | None = None
    processed_document: ProcessingResult | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ToolFileAction:
    operation: Literal["write", "create", "edit", "delete", "mkdir", "copy", "move", "provide"]
    root: Literal["session", "workspace", "vfs"]
    root_identity: str | None
    path: str
    filename: str
    size_bytes: int | None
    execution_agent_id: str | None = None
    current_directory: str | None = None
    kind: Literal["file", "directory", "collection", "path"] = "file"
    source_path: str | None = None
    source_root: Literal["session", "workspace"] | None = None
    paths: tuple[str, ...] | None = None
    archive_root_contents: bool = False
    file_id: str | None = None
    file_revision: int | None = None
    presentation: Literal["result", "interactive"] = "result"


@dataclass(slots=True)
class ToolResult:
    content: str
    metadata: dict[str, Any]
    is_error: bool = False
    attachments: tuple[ToolAttachment, ...] = ()
    file_actions: tuple[ToolFileAction, ...] = ()
    trust_level: TrustLevel | None = None
    protected_fields: tuple[str, ...] = ()

    @classmethod
    def json(
        cls,
        value: Any,
        *,
        metadata: dict[str, Any] | None = None,
        file_actions: tuple[ToolFileAction, ...] = (),
        trust_level: TrustLevel | None = None,
        protected_fields: tuple[str, ...] = (),
    ) -> ToolResult:
        return cls(
            json.dumps(model_file_roots(value), ensure_ascii=False),
            metadata or {},
            file_actions=file_actions,
            trust_level=trust_level,
            protected_fields=protected_fields,
        )

    @classmethod
    def raw_json(cls, value: Any) -> ToolResult:
        return cls(json.dumps(value, ensure_ascii=False, allow_nan=False), {})

    @classmethod
    def unavailable(cls, reason: str) -> ToolResult:
        return cls.error("tool.unavailable", params={"reason": reason, "executed": False})

    @classmethod
    def error(
        cls,
        code: str,
        *,
        field: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> ToolResult:
        payload = error_payload(
            code, field=field, params=params, fallback_code="tool.executionFailed"
        )
        descriptor = payload["error"]
        result = cls.json(payload, metadata={"errorCode": descriptor["code"]})
        result.is_error = True
        return result


@lru_cache(maxsize=256)
def _argument_schema(model: type[BaseModel]) -> dict[str, Any]:
    # Only the model declaration is static. Callers customize a private copy.
    return model.model_json_schema()


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    arguments_model: type[BaseModel] | None
    handler: Callable[[Any, ToolContext], Awaitable[ToolResult]]
    tool_type: Literal["backend", "computer", "shared"] = "backend"
    requires_search: bool = False
    requires_webfetch: bool = False
    requires_memory: bool = False
    requires_memory_write: bool = False
    required_capability: str | None = None
    required_operation: str | None = None
    group: str = "agent"
    label: str | None = None
    icon: str = "build"
    actions: tuple[ToolAction, ...] = ()
    alternative_action_groups: tuple[frozenset[str], ...] = ()
    instance_argument: str | None = None
    resource_argument: str | None = None
    policy_resource_key: str | None = None
    releases_private_data: bool = False
    authorization_factory: (
        Callable[[Any, ToolContext], tuple[PermissionRequest, ...] | Awaitable[tuple[PermissionRequest, ...]]] | None
    ) = None
    prompt_fragments: tuple[str, ...] = ()
    arguments_schema: dict[str, Any] | None = None
    approval_edit_fields: tuple[ApprovalEditField, ...] = ()
    permission_reason_instruction: str | None = None
    requires_permission_reason: bool = False
    output_preview: bool = True  # Host-only; does not bypass visibility checks or context budgets.
    parallel_read: bool = False
    discovery_hint: str | None = None

    @property
    def supports_result_protection(self) -> bool:
        return self.arguments_schema is not None and self.name.startswith("mcp_")

    def has_result_inputs(self, value: object) -> bool:
        if not self.supports_result_protection or not isinstance(value, dict):
            return False
        from mato_loop_backend.integrations.mcp.result_inputs import reference_fields

        return any(reference_fields(self.arguments_schema, value))

    def schema(self) -> dict[str, Any]:
        if self.supports_result_protection:
            from mato_loop_backend.integrations.mcp.result_inputs import input_schema

            parameters = input_schema(self.arguments_schema, offer=True)
        elif self.arguments_schema is not None:
            parameters = deepcopy(self.arguments_schema)
        else:
            parameters = deepcopy(_argument_schema(self.arguments_model))
            model_file_root_schema(parameters)
            # Repeating the full admin reference regex on every file and shell tool
            # costs more than the result handoff itself. Validation stays in Pydantic.
            properties = parameters.get("properties", {})
            if "sudo_password_ref" in properties:
                properties["sudo_password_ref"] = {
                    "type": "string", "description": "Admin credential UUID or protected input reference.",
                }
        if self.actions or self.requires_permission_reason:
            parameters.setdefault("properties", {})[PERMISSION_REASON_ARGUMENT] = {
                "type": "string",
                "minLength": 1,
                "maxLength": 500,
                **({"description": self.permission_reason_instruction} if self.permission_reason_instruction else {}),
            }
        _remove_schema_titles(parameters)
        return {"name": self.name, "description": self.description, "parameters": parameters}

    def validate_arguments(self, value: object) -> Any:
        if self.supports_result_protection and isinstance(value, dict) and "_protect_fields" in value:
            value = dict(value)
            fields = value.pop("_protect_fields")
            if not isinstance(fields, list) or not 1 <= len(fields) <= 16 or not all(
                isinstance(item, str) and 1 <= len(item) <= 128 and item.strip() for item in fields
            ):
                raise DynamicToolArgumentsError("invalid result field names", field="_protect_fields")
        if (self.actions or self.requires_permission_reason) and isinstance(value, dict):
            value = dict(value)
            reason_supplied = PERMISSION_REASON_ARGUMENT in value
            reason = value.pop(PERMISSION_REASON_ARGUMENT, None)
            if reason_supplied and (
                not isinstance(reason, str) or not reason.strip() or len(reason) > 500
            ):
                raise DynamicToolArgumentsError(
                    "permission reason is invalid", field=PERMISSION_REASON_ARGUMENT,
                    params={"reason": "invalid_value", "hint": "Use a non-blank string of at most 500 characters, or omit _reason."},
                )
        if self.arguments_schema is not None:
            _json_depth(value)
            try:
                size = len(
                    json.dumps(
                        value, ensure_ascii=True, separators=(",", ":"), allow_nan=False
                    ).encode()
                )
            except (TypeError, ValueError) as exc:
                raise DynamicToolArgumentsError("dynamic arguments are not finite JSON", params={"reason": "invalid_json"}) from exc
            if size > MAX_DYNAMIC_ARGUMENT_BYTES:
                raise DynamicToolArgumentsError("dynamic arguments exceed maximum size", params={"reason": "too_large", "maxBytes": MAX_DYNAMIC_ARGUMENT_BYTES})
            schema = self.arguments_schema
            if self.has_result_inputs(value):
                from mato_loop_backend.integrations.mcp.result_inputs import input_schema

                schema = input_schema(schema)
            validator_for(schema)(schema, registry=Registry()).validate(value)
            return value
        return self.arguments_model.model_validate(internal_file_roots(value))

    def actions_satisfied(self, capabilities: set[str]) -> bool:
        declared = {action.capability for action in self.actions}
        alternatives = frozenset().union(*self.alternative_action_groups)
        return (
            capabilities <= declared
            and declared - alternatives <= capabilities
            and all(capabilities & group for group in self.alternative_action_groups)
        )


def _remove_schema_titles(value: Any) -> None:
    if isinstance(value, dict):
        if isinstance(value.get("title"), str):
            value.pop("title")
        for item in value.values():
            _remove_schema_titles(item)
    elif isinstance(value, list):
        for item in value:
            _remove_schema_titles(item)

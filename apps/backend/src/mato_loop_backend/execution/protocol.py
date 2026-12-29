from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

from mato_loop_backend.execution.paths import absolute_path, windows_path

PROTOCOL_VERSION = 2
UPDATE_OPERATIONS = frozenset({"maintenance.start", "maintenance.update", "maintenance.update.interrupt"})
MAX_MESSAGE_BYTES = 1_048_576
MAX_REQUEST_BYTES = 262_144
MAX_EVENT_BYTES = 65_536
MAX_OUTPUT_BYTES = 1_048_576
MCP_MANAGE_OPERATION = "integration.mcp.manage"
INTERACTIVE_SHELL_RUN_OPERATION = "shell.run.chat"
FILESYSTEM_GREP_OPERATION = "filesystem.grep.extended"
EXPLORER_COPY_OPERATIONS = frozenset({"filesystem.copy.local", "filesystem.export.stream", "filesystem.import.stream"})
SUPPORTED_OPERATIONS = frozenset(
    {
        *EXPLORER_COPY_OPERATIONS,
        "cache.clear",
        "cache.ensure",
        "cache.skills.prepare",
        "cache.skills.release",
        "cache.export",
        "cache.store",
        "filesystem.resolve",
        "git.branch",
        "git.changes",
        "git.history",
        "git.repository",
        "git.review",
        "git.review.head",
        "git.worktree",
        "git.worktree.remove",
        "integration.openscad.discover",
        "integration.mcp.discover",
        "integration.mcp.call",
        MCP_MANAGE_OPERATION,
        "integration.openscad.render",
        "integration.openscad.render6",
        "integration.openscad.test",
        "integration.browser.status",
        "integration.browser.setup",
        "integration.browser.setupread",
        "integration.browser.setupwrite",
        "integration.browser.setupresize",
        "integration.browser.open",
        "integration.browser.openview",
        "integration.browser.control",
        "integration.browser.resize",
        "integration.browser.navigation",
        "integration.browser.clipboard",
        "integration.browser.view",
        "integration.browser.close",
        "integration.browser.profile",
        "integration.browser.execute",
        "integration.browser.file",
        "integration.browser.files",
        "integration.browser.upload",
        *UPDATE_OPERATIONS,
        "shell.run",
        INTERACTIVE_SHELL_RUN_OPERATION,
        "shell.inspect",
        "shell.classify",
        "administrator.run",
        "system.info",
        "terminal.close",
        "terminal.open",
        "terminal.read",
        "terminal.resize",
        "terminal.run",
        "terminal.write",
        "filesystem.copy",
        "filesystem.delete",
        "filesystem.edit",
        "filesystem.export",
        "filesystem.glob",
        FILESYSTEM_GREP_OPERATION,
        "filesystem.import",
        "filesystem.list",
        "filesystem.mkdir",
        "filesystem.move",
        "filesystem.patch",
        "filesystem.read",
        "filesystem.rename",
        "filesystem.stat",
        "filesystem.upsert",
        "filesystem.write",
    }
)


def _camel(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(part.capitalize() for part in rest)


def _absolute_path(value: str) -> str:
    return absolute_path(value)


class WireModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=_camel,
        populate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
        strict=True,
    )


class SystemInfo(WireModel):
    temporary_directory: str | None = Field(default=None, max_length=4096)
    session_temporary_directory_supported: bool = False

    _temporary_is_absolute = field_validator("temporary_directory")(
        lambda value: _absolute_path(value) if value is not None else None
    )
    operating_system: str | None = Field(default=None, min_length=1, max_length=80)
    distribution: str | None = Field(default=None, min_length=1, max_length=255)
    kernel: str | None = Field(default=None, min_length=1, max_length=160)
    architecture: str | None = Field(default=None, min_length=1, max_length=80)
    cpu_model: str | None = Field(default=None, min_length=1, max_length=255)
    logical_cpu_count: int | None = Field(default=None, ge=1, le=2147483647)
    total_memory_bytes: int | None = Field(default=None, ge=1, le=9223372036854775807)


class HelloMessage(WireModel):
    type: Literal["hello"]
    protocol_version: Literal[1, 2]
    nonce: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    agent_id: UUID
    agent_version: str = Field(min_length=1, max_length=120)
    computer_name: str = Field(min_length=1, max_length=255)
    platform: str = Field(min_length=1, max_length=120)
    operations: Annotated[list[Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)+$", max_length=80)]], Field(max_length=128)]
    home_directory: str = Field(min_length=1, max_length=4096)
    system_info: SystemInfo | None = None

    @model_validator(mode="after")
    def validate_hello(self) -> HelloMessage:
        if (self.protocol_version == PROTOCOL_VERSION) != (self.nonce is not None):
            raise ValueError("Only protocol v2 requires a connection nonce")
        _absolute_path(self.home_directory)
        if windows_path(self.home_directory) != (self.platform == "win32"):
            raise ValueError("home path does not match the agent platform")
        if len(self.operations) != len(set(self.operations)):
            raise ValueError("operations must be unique")
        return self

    @property
    def effective_operations(self) -> frozenset[str]:
        allowed = UPDATE_OPERATIONS if self.protocol_version == 1 else SUPPORTED_OPERATIONS
        return allowed.intersection(self.operations)


class WelcomeMessage(WireModel):
    type: Literal["welcome"] = "welcome"
    protocol_version: Literal[1, 2] = PROTOCOL_VERSION
    agent_id: UUID
    signing_key: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class RequestMessage(WireModel):
    type: Literal["request"] = "request"
    id: UUID
    operation: str = Field(pattern=r"^[a-z][a-z0-9]*(?:\.[a-z][a-z0-9]*)+$", max_length=64)
    arguments: dict[str, JsonValue] = Field(default_factory=dict, max_length=100)


class EventMessage(WireModel):
    type: Literal["event"]
    id: UUID
    event: Literal["stdout", "stderr", "progress"]
    data: str = Field(max_length=MAX_EVENT_BYTES)


class CancelMessage(WireModel):
    type: Literal["cancel"] = "cancel"
    id: UUID


class ResponseError(WireModel):
    code: str = Field(pattern=r"^[a-z][A-Za-z]*(?:\.[a-z][A-Za-z]*)+$", max_length=120)
    params: dict[str, JsonValue] | None = Field(default=None, max_length=20)


class ResponseMessage(WireModel):
    type: Literal["response"]
    id: UUID
    ok: bool
    result: dict[str, JsonValue] | None = None
    error: ResponseError | None = None

    @model_validator(mode="after")
    def exactly_one_outcome(self) -> ResponseMessage:
        if self.ok and (self.error is not None or self.result is None):
            raise ValueError("successful responses require only a result")
        if not self.ok and (self.error is None or self.result is not None):
            raise ValueError("failed responses require only an error")
        return self

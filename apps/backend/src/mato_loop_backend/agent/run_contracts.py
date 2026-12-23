from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class _VisibleResponse:
    content_parts: list[str] = field(default_factory=list)
    reasoning: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    generation_diagnostics: dict[str, Any] | None = None
    user_message_created_at: datetime | None = None
    reasoning_configuration: dict[str, Any] | None = None
    model_requested: bool = False

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    def partial_provider_data(self, metadata: dict[str, Any]) -> dict[str, Any]:
        # A partial response retains the sent configuration, not native completion state.
        data = {"_matoloop": metadata}
        if self.reasoning_configuration is not None:
            data["reasoning_configuration"] = self.reasoning_configuration
        return data

    def reset(self) -> None:
        self.content_parts.clear()
        self.reasoning = None
        self.warnings.clear()
        self.generation_diagnostics = None
        self.user_message_created_at = None
        self.reasoning_configuration = None
        self.model_requested = False


class AgentRunError(RuntimeError):
    def __init__(self, code: str, *, params: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


@dataclass(frozen=True, slots=True)
class ApprovalResolution:
    decision: str
    expected_revision: str | None = None
    argument_edits: tuple[tuple[tuple[str, ...], str], ...] = ()
    single_call_scope: str | None = None

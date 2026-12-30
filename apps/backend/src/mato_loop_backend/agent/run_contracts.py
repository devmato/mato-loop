from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import ChatSession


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


async def ensure_run_access(db: AsyncSession, session: ChatSession, automation: bool) -> None:
    if session.project_id is None and not automation:
        return
    access = await group_access(db, session.user_id)
    if (session.project_id is not None and not access.allows("projects")) or (automation and not access.allows("automations")):
        raise AgentRunError("auth.groupDenied")


@dataclass(frozen=True, slots=True)
class ApprovalResolution:
    decision: str
    expected_revision: str | None = None
    argument_edits: tuple[tuple[tuple[str, ...], str], ...] = ()
    single_call_scope: str | None = None

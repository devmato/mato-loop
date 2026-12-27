from typing import Self

from pydantic import Field, model_validator

from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
from mato_loop_backend.tools.access import allow
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.argument_errors import invalid_argument
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult


class ScheduleWakeupArguments(ToolArguments):
    delay_seconds: int | None = Field(default=None, strict=True, ge=60, le=3600)
    reason: str | None = Field(default=None, min_length=1, max_length=240)
    stop: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def schedule_or_cancel(self) -> Self:
        if self.stop:
            if self.model_fields_set != {"stop"}:
                raise invalid_argument("To cancel, use only stop: true.", field="stop")
        elif self.delay_seconds is None:
            raise invalid_argument("Set delay_seconds or use stop: true to cancel.", field="delay_seconds")
        elif not self.reason or not self.reason.strip():
            raise invalid_argument("Give a non-blank reason for the follow-up.", field="reason")
        else:
            self.reason = self.reason.strip()
        return self


_WAKEUP = ToolAction("agent.wakeup", "Automatisch fortsetzen", category="write", mutates=True)


async def _schedule_wakeup(arguments: ScheduleWakeupArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.agent import wakeups

    run_id = context.run_id
    request = PermissionRequest(
        capability=_WAKEUP.capability, resource_type="agent_wakeup", resource_scope=str(run_id),
        action_kind="schedule_wakeup", risk_level="low",
        title="Automatische Fortsetzung abbrechen?" if arguments.stop else "Aufgabe automatisch fortsetzen?",
        summary=("Die geplante Fortsetzung dieser Aufgabe wird abgebrochen." if arguments.stop else
                 "Der Agent wartet und setzt diese Aufgabe automatisch fort. Ein vorhandener Timer wird ersetzt."),
        display_items=() if arguments.stop else (
            PermissionDisplayItem("Wartezeit", f"{arguments.delay_seconds} Sekunden"),
            PermissionDisplayItem("Grund", arguments.reason),
        ),
        available_decisions=("allow_once", "deny"),
    )
    if not await allow(context, request):
        return ToolResult.error("permission.denied")
    # A user action may have arrived while the model or the approval was pending.
    timer = wakeups.pending(run_id)
    if timer and timer.action:
        return ToolResult.unavailable("wakeup_changed")
    return ToolResult.json(await wakeups.schedule(run_id, arguments.delay_seconds, arguments.reason))


SCHEDULE_WAKEUP = ToolDefinition(
    "schedule_wakeup",
    "Call alone to resume this task later. Set delay_seconds (60-3600) and reason to start or replace the timer. "
    "Use stop: true alone to cancel. Do not poll subagents or background jobs.",
    ScheduleWakeupArguments, _schedule_wakeup, group="agent", label=_WAKEUP.label, icon="alarm", actions=(_WAKEUP,),
)

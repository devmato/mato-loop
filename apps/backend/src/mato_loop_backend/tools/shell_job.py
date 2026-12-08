from sqlalchemy import select

from mato_loop_backend.execution import shell_jobs
from mato_loop_backend.models import Message, ShellJob
from mato_loop_backend.permissions.policy import PermissionRequest
from mato_loop_backend.tools.access import allow
from mato_loop_backend.tools.actions import _SESSION_TOOL_RESULT_READ, _SHELL_JOB_STOP
from mato_loop_backend.tools.arguments import ShellJobArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult


async def _visible_ids(context: ToolContext, rows: list[ShellJob]) -> set[str]:
    if not rows:
        return set()
    host = Message.provider_data["_matoloop"]
    execution_id = host["shellExecution"]["id"].as_string()
    return set((await context.db.scalars(select(execution_id).where(
        Message.session_id == context.session.id, Message.role == "tool",
        Message.trust_level == context.model_trust_level.value,
        host["toolName"].as_string() == "shell_run", execution_id.in_([str(row.id) for row in rows]),
    ))).all())


def _summary(row: ShellJob, live: shell_jobs.LiveShellJob | None) -> dict:
    payload = live.summary() if live is not None else shell_jobs.job_payload(row)
    payload["command"] = payload["command"][:240]
    return payload


async def _shell_job(arguments: ShellJobArguments, context: ToolContext) -> ToolResult:
    if not context.shell_background_allowed:
        return ToolResult.error("tool.unavailable")
    session_id, user_id = context.session.id, context.session.user_id
    stop = arguments.action == "stop"
    job_id = arguments.job_id
    if job_id is not None:
        row = await context.db.get(ShellJob, job_id)
        if row is None or row.session_id != session_id or not await _visible_ids(context, [row]):
            return ToolResult.error("process.jobNotFound")
    request = PermissionRequest(
        capability=(_SHELL_JOB_STOP if stop else _SESSION_TOOL_RESULT_READ).capability,
        resource_type="shell_job" if job_id else "shell_job_collection",
        resource_scope=str(job_id or session_id), action_kind="shell_job", risk_level="medium" if stop else "low",
        title="Shell-Hintergrundjob stoppen?" if stop else "Shell-Hintergrundjobs lesen?",
        summary=("Der Agent möchte diesen laufenden Shell-Befehl abbrechen." if stop
                 else "Der Agent möchte Shell-Job-Daten aus diesem Chat lesen."),
        resource_display=(row.command[:240] if stop else None),
        available_decisions=("allow_once", "deny"),
    )
    if not await allow(context, request):
        return ToolResult.error("permission.denied")
    if job_id is None:
        rows = await shell_jobs.recent_jobs(context.db, session_id)
        visible = await _visible_ids(context, rows)
        return ToolResult.json({"jobs": [_summary(item, shell_jobs.live_job(session_id, item.id))
                                         for item in rows if str(item.id) in visible], "contentIsUntrusted": True})

    # Approval can outlast the job. Recheck the source and find its current live handle.
    row = await context.db.get(ShellJob, job_id, populate_existing=True)
    if row is None or row.session_id != session_id or not await _visible_ids(context, [row]):
        return ToolResult.error("process.jobNotFound")
    live = shell_jobs.live_job(session_id, job_id)
    if live is not None and live.user_id != user_id:
        return ToolResult.error("process.jobNotFound")
    if stop:
        payload = await live.stop() if live is not None else shell_jobs.job_payload(row)
        return ToolResult.json({"jobId": str(job_id), "status": payload["status"]})
    current = live.row if live is not None else row
    return ToolResult.json({
        "job": _summary(row, live), "contentIsUntrusted": True,
        "output": shell_jobs.model_output(current.output, failed=current.status not in (*shell_jobs.ACTIVE, "completed")),
    })


SHELL_JOB = ToolDefinition(
    "shell_job",
    "List background shell jobs in this chat, inspect one job's status and bounded output, or stop it by job_id. "
    "Use only when needed; completion is delivered automatically. Do not poll or restart commands.",
    ShellJobArguments, _shell_job, group="process", label="Shell-Hintergrundjobs", icon="terminal",
    actions=(_SESSION_TOOL_RESULT_READ, _SHELL_JOB_STOP),
    alternative_action_groups=(frozenset({_SESSION_TOOL_RESULT_READ.capability, _SHELL_JOB_STOP.capability}),),
)

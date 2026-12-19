from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.subagents import parent_run_for_child
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    VoiceConnection,
    VoiceDelegation,
    VoiceOperation,
)
from mato_loop_backend.permissions.decisions import (
    ApprovalDecisionError,
    decide_agent_action,
)
from mato_loop_backend.settings.models import TrustLevel

SENSITIVE_CAPABILITIES = {
    "integration.private_data.release",
    "memory.write",
    "secrets.access",
    "secrets.write",
    "session.handoff",
    "session.read_sensitive",
    "skills.write",
}
SENSITIVE_RESOURCE_TYPES = {"execution_administrator", "secret", "personal_variable_collection"}


def voice_approval_intent(transcript: str) -> Literal["approve", "deny", "explain", "repeat"] | None:
    text = re.sub(r"\s+", " ", transcript.casefold()).strip(" \t\r\n.,!")
    if re.fullmatch(r"(?:nein(?:[,.]? (?:lieber nicht|(?:bitte )?nicht (?:erlauben|genehmigen)))?|no|"
                    r"(?:bitte )?nicht (?:erlauben|genehmigen)|ablehnen|verweigern|stopp)", text):
        return "deny"
    if re.fullmatch(r"(?:sagen wir mal )?ja|jep|yes|einverstanden|genehmigen|erlauben|"
                    r"(?:ja[,.]? )?mach (?:das|ruhig)|klar[,.]? kannst du machen", text):
        return "approve"
    if re.fullmatch(r"(?:m+h+m*|okay|ok|ja\?|vielleicht)", text):
        return "repeat"
    if re.search(r"\b(mehr (?:informationen|infos|details)|erkl[aä]r\w*|erl[aä]uter\w*|"
                 r"was genau|was (?:ist|bedeutet|hei[sß]t)|welch\w+ [^?]+ genau|genauere details)\b", text):
        return "explain"
    return None


def voice_approval_allowed(approval: ApprovalRequest, trust: TrustLevel) -> bool:
    if (
        trust != TrustLevel.PRIVATE
        or approval.request_type != "agent_action"
        or approval.status != "pending"
        or approval.action_kind == "terminal_command"
        or "allow_once" not in approval.available_decisions
        or approval.capability in SENSITIVE_CAPABILITIES
        or approval.resource_type in SENSITIVE_RESOURCE_TYPES
        or approval.action_kind in {"build_skill", "edit_skill"}
        or approval.action_kind.endswith("_delete")
        or approval.capability.endswith(".delete")
        or not approval.summary.strip()
        or len(approval.summary) > 1000
        or len(str(approval.payload.get("resourceDisplay") or "")) > 500
        or approval.payload.get("sensitiveAccess") is True
    ):
        return False
    categories = set()
    shell_categories = approval.payload.get("shellCategories")
    if isinstance(shell_categories, list):
        categories.update(
            category for category in shell_categories if isinstance(category, str)
        )
    grants = approval.payload.get("sessionGrants")
    if isinstance(grants, list):
        categories.update(
            grant.get("category")
            for grant in grants
            if isinstance(grant, dict) and isinstance(grant.get("category"), str)
        )
    display_items = approval.payload.get("displayItems")
    if isinstance(display_items, list) and any(
        isinstance(item, dict)
        and item.get("label") in {
            "Besonders geschützte Pfade",
            "Mögliche Secret-Ausgabe",
        }
        for item in display_items
    ):
        return False
    return not categories.intersection({"delete", "read_sensitive"})


def voice_approval_prompt(approval: ApprovalRequest, *, explain: bool = False) -> str:
    # The model's reason can add context, but must never replace the host's action description.
    summary = approval.summary.strip().rstrip('.')
    resource = approval.payload.get("resourceDisplay")
    details = []
    reason = (approval.reason or "").strip()
    if reason and reason != "Keine Begründung angegeben" and reason not in summary:
        details.append(reason[:500].rstrip('.'))
    if isinstance(resource, str) and resource.strip() and resource.strip() not in summary:
        details.append(resource.strip())
    if explain:
        for item in (approval.payload.get("displayItems") or [])[:5]:
            if isinstance(item, dict) and isinstance(item.get("value"), str) and item["value"] not in summary:
                details.append(f"{str(item.get('label', ''))[:60]}: {item['value'][:200]}")
    if summary.startswith("Der Agent möchte "):
        question = f"Darf ich {summary.removeprefix('Der Agent möchte ')}?"
    else:
        question = f"{summary}. Soll ich das einmal machen?"
    return ". ".join([*details, question])


async def pending_voice_approval(
    db: AsyncSession, task: VoiceDelegation, *, approval_id: UUID | None = None,
    exclude: set[UUID] | None = None, lock: bool = False,
) -> ApprovalRequest | None:
    """Child approvals belong to the origin chat but wait on the actual child run."""
    if not task.active or not task.run_id or task.work_session_id != task.source_session_id:
        return None
    query = (
        select(ApprovalRequest, AgentRun.session_id, ChatSession.parent_session_id)
        .join(AgentRun, AgentRun.id == ApprovalRequest.run_id)
        .join(ChatSession, ChatSession.id == AgentRun.session_id)
        .where(
            ApprovalRequest.user_id == task.user_id, ApprovalRequest.session_id == task.source_session_id,
            ApprovalRequest.status == "pending", ApprovalRequest.request_type == "agent_action",
            ApprovalRequest.action_kind != "terminal_command", AgentRun.status == "waiting_approval",
            ChatSession.user_id == task.user_id,
        ).order_by(ApprovalRequest.created_at, ApprovalRequest.id)
    )
    if approval_id is not None:
        query = query.where(ApprovalRequest.id == approval_id)
    if exclude:
        query = query.where(ApprovalRequest.id.not_in(exclude))
    if lock:
        query = query.with_for_update(of=ApprovalRequest).execution_options(populate_existing=True)
    for approval, session_id, parent_id in await db.execute(query):
        if approval.run_id == task.run_id and session_id == task.source_session_id:
            return approval
        if (parent_id == task.source_session_id and approval.payload.get("subagentSessionId") == str(session_id)
                and parent_run_for_child(approval.run_id) == task.run_id):
            return approval
    return None


async def perform_approval(
    db: AsyncSession, connection: VoiceConnection, item_id: str, task_id: UUID, approval_id: UUID,
    action: Literal["approve", "deny"], *, trust: TrustLevel,
    revalidate: Callable[[AsyncSession], Awaitable[VoiceConnection]],
) -> dict:
    # One transcript can either start/continue work or decide one approval, never both.
    if await db.scalar(select(VoiceOperation.id).where(
        VoiceOperation.connection_id == connection.id, VoiceOperation.provider_call_id == item_id,
    )):
        return {"error": {"code": "voice.approvalOutcomeUnknown"}}
    operation = VoiceOperation(connection_id=connection.id, provider_call_id=item_id, name=f"approval.{action}")
    db.add(operation)
    await db.flush()
    operation_id = operation.id
    await db.commit()
    current = await revalidate(db)
    task = await db.scalar(select(VoiceDelegation).join(AgentRun, AgentRun.id == VoiceDelegation.run_id).where(
        VoiceDelegation.id == task_id, VoiceDelegation.user_id == current.user_id,
        VoiceDelegation.source_session_id == current.session_id, VoiceDelegation.active.is_(True),
        AgentRun.session_id == current.session_id, AgentRun.status.in_(("running", "waiting_input", "waiting_approval")),
    ).with_for_update(of=VoiceDelegation))
    approval = await pending_voice_approval(db, task, approval_id=approval_id, lock=True) if task else None
    if not approval or current.status != "active":
        result = {"error": {"code": "approval.alreadyDecided"}}
    elif not voice_approval_allowed(approval, trust):
        result = {"error": {"code": "approval.decisionUnavailable"}}
    else:
        decision = "allow_once" if action == "approve" else "deny"
        try:
            result = await decide_agent_action(db, approval, decision)
        except ApprovalDecisionError as exc:
            result = {"error": {"code": exc.code}}
    operation = await db.get(VoiceOperation, operation_id)
    operation.result = {"approvalId": str(approval_id), **result}
    await db.commit()
    return result

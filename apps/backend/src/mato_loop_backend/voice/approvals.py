from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.messaging.approvals import build_approval_prompt_text
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    VoiceConnection,
    VoiceDelegation,
    VoiceOperation,
)
from mato_loop_backend.permissions.decisions import (
    ApprovalDecisionError,
    decide_agent_action,
)
from mato_loop_backend.settings.models import TrustLevel


class VoiceApprovalArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["approve", "deny", "explain"]
    task_id: UUID
    approval_id: UUID


class VoiceApprovalExplanation(VoiceApprovalArguments):
    action: Literal["explain"]


APPROVAL_TOOL = {
    "type": "function",
    "name": "voice_approval",
    "description": (
        "Explain the exact pending approval supplied by the host when asked. "
        "Only the host can act on a spoken decision."
    ),
    "parameters": VoiceApprovalExplanation.model_json_schema(),
}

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


def voice_approval_intent(transcript: str) -> Literal["approve", "deny", "explain"] | None:
    text = re.sub(r"\s+", " ", transcript.casefold()).strip(" \t\r\n.,!?")
    if not text:
        return None
    if re.search(
        r"\b(mehr (?:informationen|infos|details)|erkl[aä]r\w*|erl[aä]uter\w*|"
        r"was (?:genau )?(?:ist|bedeutet|hei[sß]t)|genauere details)\b",
        text,
    ):
        return "explain"
    if re.fullmatch(r"(?:nein(?:[,.]? (?:bitte )?nicht (?:erlauben|genehmigen))?|no|"
                    r"(?:bitte )?nicht (?:erlauben|genehmigen)|ablehnen|verweigern|stopp)", text):
        return "deny"
    if re.fullmatch(r"(?:sagen wir mal )?(?:ja|jep|yes|okay|ok|einverstanden|genehmigen|erlauben)", text):
        return "approve"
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


def voice_approval_prompt(
    approval: ApprovalRequest, task: VoiceDelegation, trust: TrustLevel
) -> dict:
    allowed = voice_approval_allowed(approval, trust)
    payload = {
        "kind": "approval",
        "taskId": str(task.id),
        "approvalId": str(approval.id),
        "voiceApprovalAllowed": allowed,
        "uiApprovalRequired": not allowed,
        "availableAnswers": ["yes", "no", "more_information"],
    }
    if trust != TrustLevel.PRIVATE:
        payload["summary"] = "Eine Aktion benötigt eine Freigabe im Chat."
        return payload
    reason = (
        approval.reason.strip()
        if isinstance(approval.reason, str)
        and approval.reason.strip()
        and approval.reason.strip() != "Keine Begründung angegeben"
        else None
    )
    summary = approval.summary[:1_000]
    payload.update(
        {
            "title": approval.title[:240],
            "summary": summary,
            "actionSummary": reason[:1_000] if reason else summary,
            **({"reason": reason[:1_000]} if reason else {}),
            "resource": (
                approval.payload.get("resourceDisplay", "")[:500]
                if isinstance(approval.payload.get("resourceDisplay"), str)
                else ""
            ),
        }
    )
    return payload


def voice_approval_explanation(
    approval: ApprovalRequest, task: VoiceDelegation, trust: TrustLevel
) -> dict:
    payload = {
        **voice_approval_prompt(approval, task, trust),
        "status": "pending",
    }
    if trust == TrustLevel.PRIVATE:
        payload["details"] = build_approval_prompt_text(approval)
    else:
        payload["details"] = (
            "Die Details bleiben aus Datenschutzgründen im Chat. "
            "Öffne die Freigabe dort, um sie zu prüfen."
        )
    return payload


async def perform_approval(
    db: AsyncSession,
    connection: VoiceConnection,
    call_id: str,
    arguments: VoiceApprovalArguments,
    *,
    trust: TrustLevel,
    revalidate: Callable[[AsyncSession], Awaitable[VoiceConnection]],
) -> dict:
    previous = await db.scalar(
        select(VoiceOperation).where(
            VoiceOperation.connection_id == connection.id,
            VoiceOperation.provider_call_id == call_id,
        )
    )
    if previous:
        return previous.result or {
            "error": {"code": "voice.approvalOutcomeUnknown"}
        }
    operation = VoiceOperation(
        connection_id=connection.id,
        provider_call_id=call_id,
        name=f"approval.{arguments.action}",
    )
    db.add(operation)
    await db.flush()

    task = await db.scalar(
        select(VoiceDelegation)
        .where(
            VoiceDelegation.id == arguments.task_id,
            VoiceDelegation.user_id == connection.user_id,
            VoiceDelegation.source_session_id == connection.session_id,
            VoiceDelegation.active.is_(True),
        )
        .with_for_update()
    )
    approval = await db.get(ApprovalRequest, arguments.approval_id)
    run = (
        await db.get(AgentRun, task.run_id)
        if task is not None and task.run_id is not None
        else None
    )
    valid = (
        task is not None
        and run is not None
        and approval is not None
        and approval.id == arguments.approval_id
        and approval.user_id == connection.user_id
        and approval.session_id == connection.session_id
        and approval.run_id == run.id == task.run_id
        and approval.request_type == "agent_action"
        and approval.action_kind != "terminal_command"
        and approval.status == "pending"
        and run.status == "waiting_approval"
    )
    if not valid:
        return await _finish(
            db,
            operation.id,
            {
                "kind": "approval",
                "approvalId": str(arguments.approval_id),
                "status": "unavailable",
                "requiresUi": True,
                "error": {"code": "approval.alreadyDecided"},
            },
        )

    assert task is not None and approval is not None
    await db.commit()
    await revalidate(db)
    await db.refresh(approval, with_for_update=True)
    if approval.status != "pending":
        return await _finish(
            db,
            operation.id,
            {
                "kind": "approval",
                "approvalId": str(approval.id),
                "status": approval.status,
                "requiresUi": False,
                "error": {"code": "approval.alreadyDecided"},
            },
        )
    if arguments.action == "explain":
        return await _finish(
            db, operation.id, voice_approval_explanation(approval, task, trust)
        )
    if arguments.action == "approve" and not voice_approval_allowed(approval, trust):
        return await _finish(
            db,
            operation.id,
            {
                **voice_approval_prompt(approval, task, trust),
                "status": "pending",
                "requiresUi": True,
                "error": {"code": "approval.decisionUnavailable"},
            },
        )

    decision = "allow_once" if arguments.action == "approve" else "deny"
    try:
        result = await decide_agent_action(db, approval, decision)
    except ApprovalDecisionError as exc:
        return await _finish(
            db,
            operation.id,
            {
                "kind": "approval",
                "approvalId": str(approval.id),
                "status": approval.status,
                "requiresUi": True,
                "error": {"code": exc.code},
            },
        )
    return await _finish(
        db,
        operation.id,
        {
            "kind": "approval",
            "taskId": str(task.id),
            "approvalId": str(approval.id),
            "status": result["status"],
            "decision": result["decision"],
            "requiresUi": False,
        },
    )


async def _finish(db: AsyncSession, operation_id: UUID, result: dict) -> dict:
    operation = await db.get(VoiceOperation, operation_id)
    assert operation is not None
    operation.result = result
    await db.commit()
    return result

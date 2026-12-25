from __future__ import annotations

import re
from typing import Literal, NamedTuple
from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.channel_approvals import approval_presentation, approval_revision
from mato_loop_backend.models import ApprovalRequest, VoiceConnection, VoiceOperation
from mato_loop_backend.permissions.decisions import (
    ApprovalDecisionError,
    decide_agent_action,
)
from mato_loop_backend.voice import controller, steering
from mato_loop_backend.voice.admission import active_session_task, pending


class SpokenApproval(NamedTuple):
    task_id: UUID
    approval_id: UUID
    scope: str
    revision: str | None = None

    @classmethod
    def for_request(cls, task_id: UUID, approval: ApprovalRequest) -> SpokenApproval:
        return cls(task_id, approval.id, approval.payload["runActionScope"], approval_revision(approval))


def voice_approval_intent(transcript: str) -> Literal["approve", "deny"] | None:
    text = re.sub(r"\s+", " ", transcript.casefold()).strip(" \t\r\n.,!")
    if re.fullmatch(r"(?:nein(?:[,.]? (?:danke|doch nicht|lieber nicht|(?:bitte )?nicht (?:erlauben|genehmigen)))?|no|"
                    r"(?:bitte )?nicht (?:erlauben|genehmigen)|ablehnen|verweigern)", text):
        return "deny"
    if re.fullmatch(r"ja(?:[,.]? bitte)?|jep|yes|einverstanden|genehmigen|erlauben|"
                    r"(?:ja[,.]? )?mach (?:das|ruhig)(?: bitte)?|klar[,.]? kannst du machen", text):
        return "approve"
    return None


def voice_approval_prompt(approval: ApprovalRequest) -> str | None:
    return approval_presentation(approval, voice=True)


class Explanation(controller.VoiceTool):
    """Explain the pending action without deciding it."""

    reply: str = Field(max_length=480)


EXPLAIN = (controller.SPEAKING_STYLE + ' For a question about this pending action explain its purpose in one sentence '
           'using only supplied facts. Never ask for consent, recommend a decision, claim execution or give instructions. '
           'Return only OTHER for a clearly unrelated request. For uncertainty, conditions or repetition return only REPEAT.')


async def explanation_context(db, connection, spoken):
    task = await active_session_task(db, connection)
    request = await pending(db, task, ApprovalRequest, request_id=spoken.approval_id)
    if request and (prompt := voice_approval_prompt(request)) and SpokenApproval.for_request(task.id, request) == spoken:
        return {'pendingAction': prompt}
    return None


async def explain_approval(db, live, connection: VoiceConnection, spoken: SpokenApproval, text: str, hint) -> str | None:
    """None means a new topic. No model output can decide the approval."""
    facts = await explanation_context(db, connection, spoken)
    if not facts:
        return ''
    if live.native:
        reply = controller.spoken_reply(hint.reply) if isinstance(hint, Explanation) else ''
    else:
        reply = await steering.dialogue(db, live, EXPLAIN, **facts, utterance=text)
    if reply == 'OTHER':
        return None
    return '' if reply == 'REPEAT' or '?' in reply else reply


async def perform_approval(
    db: AsyncSession, current: VoiceConnection, operation: VoiceOperation, spoken: SpokenApproval,
    action: Literal["approve", "deny"],
) -> dict:
    task_id, approval_id, scope = spoken.task_id, spoken.approval_id, spoken.scope
    task = await active_session_task(db, current, lock=True)
    approval = await pending(db, task, ApprovalRequest, request_id=approval_id, lock=True)
    if not approval or task.id != task_id or current.status != "active":
        result = {"error": {"code": "approval.alreadyDecided"}}
    elif not voice_approval_prompt(approval) or spoken != SpokenApproval.for_request(task_id, approval):
        result = {"error": {"code": "approval.decisionUnavailable"}}
    else:
        decision = "allow_once" if action == "approve" else "deny"
        try:
            result = await decide_agent_action(db, approval, decision, single_call_scope=scope if action == "approve" else None)
        except ApprovalDecisionError as exc:
            result = {"error": {"code": exc.code}}
    operation.name = f'approval.{action}'
    operation.result = {"approvalId": str(approval_id), **result}
    await db.commit()
    return result

"""Private notification snapshots. Rebuild under lock before accepting an action."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, replace
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import and_, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.models import (
    ApprovalRequest,
    ChatSession,
    Message,
    Notification,
    QuestionRequest,
)
from mato_loop_backend.models.agent import TBS_CUSTOMER_QUESTION_ID
from mato_loop_backend.notification_content import notification_body_preview, notification_title
from mato_loop_backend.permissions.push import push_approval_summary
from mato_loop_backend.sessions.state import archived_session_clause, deleted_session_clause

MAX_REFS = 16
DESKTOP_CONTEXT = "desktop-login-v1"
APPROVAL_ACTIONS = {
    "ML_APPROVAL": {"allow_once", "deny"},
    "ML_APPROVAL_SESSION": {"allow_once", "allow_session", "deny"},
    "ML_APPROVAL_SESSION_ONLY": {"allow_session", "deny"},
    "ML_APPROVAL_MEMORY": {"approve", "deny"},
}
ACTIONS = {
    "ML_MESSAGE": {"read", "reply"}, "ML_READ": {"read"}, "ML_QUESTION": {"answer"},
    "ML_CHOICE_2": {"option1", "option2"}, "ML_CHOICE_3": {"option1", "option2", "option3"},
    "ML_YESNO": {"yes", "no"}, **APPROVAL_ACTIONS,
}


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()


def _digest(*values) -> str:
    return hashlib.sha256(_json(values)).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    refs: tuple[UUID, ...]
    fallback: str
    title: str = ""
    body: str = ""
    category: str = ""
    revision: str = ""
    session_id: UUID | None = None
    approval_id: UUID | None = None
    draft_revision: str | None = None
    question_id: UUID | None = None

    def _target(self, fallback: dict | None = None) -> dict:
        # A tap navigates independently of whether a shortcut can safely be offered.
        if self.session_id:
            target = {"type": "session", "sessionId": str(self.session_id)}
            if self.approval_id:
                target["approvalId"] = str(self.approval_id)
            elif self.question_id:
                target["questionId"] = str(self.question_id)
            return target
        if self.approval_id:
            return {"type": "memoryApproval", "approvalId": str(self.approval_id)}
        return fallback or {"type": "actions"}

    def desktop_payload(self, login_id: UUID, notification_id: UUID | None) -> dict:
        notice = {"title": self.title or "MatoLoop", "body": self.body or self.fallback,
                  "target": self._target(), "silent": False, "category": self.category, "ref": str(self.refs[0])}
        if notification_id:
            notice["notificationId"] = str(notification_id)
        if self.category in ACTIONS:
            notice["ticket"] = self.ticket(CredentialCipher(), login_id, DESKTOP_CONTEXT, int(time.time()))
        return {"version": 1, "notification": notice}

    def ticket(self, cipher: CredentialCipher, subscription: UUID, key: str, issued: int) -> str:
        # The device key alone must not allow creating or widening a server action.
        mac = cipher.derive_key(b"ios-action-v1:" + _json([
            subscription, key, self.refs, self.category, self.session_id, self.revision, issued,
        ]))
        return f"{issued}.{mac.hex()}"

    def accepts(self, cipher: CredentialCipher, subscription: UUID, key: str, action: str, ticket: str) -> bool:
        if not key or action not in ACTIONS.get(self.category, ()) or not ticket.isascii():
            return False
        try:
            issued = int(ticket.partition(".")[0])
        except ValueError:
            return False
        return 0 <= time.time() - issued <= 900 and hmac.compare_digest(
            ticket, self.ticket(cipher, subscription, key, issued),
        )

    def enrich(self, payload: dict, cipher: CredentialCipher, key: str | None, badge: int,
               *, target: dict | None = None) -> None:
        aps = payload["aps"]
        aps["alert"]["body"] = self.fallback
        # A zero badge also removes delivered notifications, including pending reminders.
        if badge:
            aps["badge"] = badge
        subscription = UUID(payload["subscriptionId"])
        if self.session_id:
            aps["thread-id"] = cipher.derive_key(b"ios-thread-v1:" + subscription.bytes + self.session_id.bytes).hex()
        if not key:
            return
        target = self._target(target)
        content = {"title": self.title or "MatoLoop", "body": self.body or self.fallback,
                   "category": self.category, "target": target, "refs": self.refs}
        if self.category in ACTIONS:
            content["action"] = self.ticket(cipher, subscription, key, int(time.time()))
        # Budget the encoded bytes, including nonce and GCM tag. Never discard the
        # encrypted destination or offer a decision without its preview.
        plaintext = _json(content)
        if len(_json(payload)) + 4 * ((len(plaintext) + 28 + 2) // 3) >= 3900:
            plaintext = _json({"title": "MatoLoop", "body": self.fallback, "category": "",
                               "target": target, "refs": self.refs})
        nonce = os.urandom(12)
        aad = f"MatoLoop.push.v1:{subscription}".encode()
        encrypted = AESGCM(base64.b64decode(key, validate=True)).encrypt(nonce, plaintext, aad)
        payload["sealed"] = base64.b64encode(nonce + encrypted).decode()
        aps["mutable-content"] = 1


def _session_context(session: ChatSession) -> str:
    return _digest(session.id, session.user_id, session.project_id, session.agent_profile_id,
                   session.model_config_id, session.trust_level, session.preferred_execution_agent_id,
                   session.current_directory, session.coding_workspace, session.session_profile)


def _question(item: QuestionRequest, session: ChatSession | None) -> Snapshot:
    fallback = Snapshot((item.id,), "Rückfrage in MatoLoop öffnen.", session_id=item.session_id, question_id=item.id)
    if not session or not item.questions or any(
        q.get("id") == TBS_CUSTOMER_QUESTION_ID or q.get("type") not in {"free_text", "single_choice", "multiple_choice"}
        for q in item.questions
    ):
        return fallback
    q = item.questions[0]
    text = " ".join(q.get("question", "").split())
    if not text or not text.isprintable():
        return fallback
    if len(text) > 220:
        text = text[:219].rstrip() + "…"
    fallback = replace(fallback, title=f"Rückfrage · {session.title[:70]}", body=f"{text}\nIn MatoLoop öffnen.")
    if len(item.questions) != 1:
        return fallback
    if q.get("type") == "free_text":
        category = "ML_QUESTION"
    elif q.get("type") == "single_choice" and 2 <= len(options := q.get("options", [])) <= 3:
        labels = [option["label"] for option in options]
        descriptions = [" ".join((option.get("description") or "").split()) for option in options]
        if not all(s.isprintable() for s in [*labels, *descriptions]):
            return fallback
        yes_no = len(labels) == 2 and {label.casefold() for label in labels} in ({"ja", "nein"}, {"yes", "no"})
        category = "ML_YESNO" if yes_no else f"ML_CHOICE_{len(labels)}"
        # Preserve the full meaning and order of each shortcut, including qualifications.
        if not yes_no or any(descriptions):
            for i, (label, description) in enumerate(zip(labels, descriptions, strict=True), 1):
                text += "\n" + ("" if yes_no else f"{i}. ") + label + (f": {description}" if description else "")
            if len(text) > 500:
                return fallback
    else:
        return fallback
    return replace(fallback, body=text, category=category,
                   revision=_digest(_session_context(session), item.run_id, item.questions))


def pending_requests(user_id: UUID, ids: set[UUID]):
    """The same ownership and pending checks apply to reminders, actions and device sync."""
    available = ~deleted_session_clause()
    approvals = select(ApprovalRequest.id, ApprovalRequest.session_id, ApprovalRequest.request_type).outerjoin(ChatSession, ChatSession.id == ApprovalRequest.session_id).where(
        ApprovalRequest.id.in_(ids), ApprovalRequest.user_id == user_id, ApprovalRequest.status == "pending",
        or_(and_(ChatSession.user_id == user_id, available),
            and_(ApprovalRequest.session_id.is_(None), ApprovalRequest.request_type == "memory_change")),
    )
    questions = select(QuestionRequest.id, QuestionRequest.session_id, literal("question")).join(ChatSession, ChatSession.id == QuestionRequest.session_id).where(
        QuestionRequest.id.in_(ids), QuestionRequest.status == "pending", ChatSession.user_id == user_id, available,
    )
    return approvals.union_all(questions)


async def pending_ids(db: AsyncSession, user_id: UUID, ids: set[UUID]) -> set[UUID]:
    return set(await db.scalars(pending_requests(user_id, ids)))


async def _chat(db, owner, session_id):
    query = select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == owner,
                                      ~deleted_session_clause(), ~archived_session_clause())
    return await db.scalar(query)


async def request_snapshot(db: AsyncSession, owner: UUID, ids: set[UUID], *, lock=False,
                           session_id: UUID | None = None) -> Snapshot | None:
    refs = tuple(sorted(await pending_ids(db, owner, ids)))
    if not refs:
        return None
    if len(refs) > 1:
        return Snapshot(refs[:MAX_REFS], f"{len(refs)} offene Anfragen warten auf dich.", session_id=session_id)
    approval = await db.get(ApprovalRequest, refs[0], with_for_update=lock)
    if approval:
        if (approval.status != "pending" or approval.user_id != owner or approval.decision is not None
                or approval.resolved_at is not None or approval.action_kind == "terminal_command"):
            return None
        fallback = Snapshot(refs, "Eine Freigabe wartet auf dich.", category="ML_APPROVAL_REVIEW",
                            session_id=approval.session_id, approval_id=approval.id)
        memory = approval.request_type == "memory_change"
        session = await _chat(db, owner, approval.session_id) if approval.session_id else None
        if (approval.session_id and not session) or (not memory and (not session or not approval.run_id)):
            return fallback
        title = f"Freigabe · {session.title[:70]}" if session else "Memory-Vorschlag"
        decisions = set(approval.available_decisions)
        category = next((name for name, actions in APPROVAL_ACTIONS.items() if decisions == actions), None)
        if not category or memory != ("approve" in decisions):
            return replace(fallback, title=title)
        # A preview is presentation only. The ticket covers even the parts not shown.
        summary = push_approval_summary(approval)
        revision = _digest(summary, _session_context(session) if session else None,
                           *(getattr(approval, c.key) for c in ApprovalRequest.__table__.columns))
        draft = (approval.payload or {}).get("draftFile")
        return replace(fallback, title=title, body=summary, category=category, revision=revision,
                       draft_revision=draft.get("initialRevision") if isinstance(draft, dict) else None)
    question = await db.get(QuestionRequest, refs[0], with_for_update=lock)
    if not question or question.status != "pending":
        return None
    session = await _chat(db, owner, question.session_id)
    return _question(question, session)


async def siri_snapshot(
    db: AsyncSession, owner: UUID, session_id: UUID, result_id: UUID, *, notice: bool = False,
) -> Snapshot | None:
    if notice:
        return await notice_snapshot(db, owner, {result_id}, spoken=True)
    # A foreground chat on another device can prevent or consume the normal unread notice.
    message = await db.scalar(select(Message).join(ChatSession, Message.session_id == ChatSession.id).where(
        ChatSession.user_id == owner, ChatSession.id == session_id, ~deleted_session_clause(),
        Message.id == result_id, Message.role == "assistant", Message.generation_status == "completed",
    ))
    if message is None:
        return None
    notice_id = await db.scalar(select(Notification.id).where(
        Notification.user_id == owner, Notification.session_id == session_id,
        Notification.kind == "session.response", Notification.read_at.is_(None),
        Notification.deduplication_key == f"message:{result_id}",
    ))
    snapshot = await notice_snapshot(db, owner, {notice_id}) if notice_id else None
    if not snapshot:
        # No unread notice means no read/reply ticket. The tap still opens the correct chat.
        snapshot = Snapshot((), "Eine neue Antwort ist verfügbar.", "MatoLoop", session_id=session_id)
    body = ("Die Anfrage ist fehlgeschlagen. Details findest du im Chat." if message.error_code else
            notification_body_preview(message.content[:4000], limit=220, spoken=True))
    return replace(snapshot, body=body or "Die Antwort findest du im Chat.")


def notification_request_id(item: Notification) -> UUID | None:
    if item.kind == "question.requested" and item.deduplication_key.startswith("question:"):
        try:
            return UUID(item.deduplication_key.removeprefix("question:"))
        except ValueError:
            return None
    return item.approval_id


async def notice_snapshot(db: AsyncSession, owner: UUID, ids: set[UUID], *, lock=False, spoken=False) -> Snapshot | None:
    query = select(Notification).outerjoin(ChatSession).where(
        Notification.user_id == owner, Notification.id.in_(ids), Notification.read_at.is_(None),
        Notification.session_id.is_(None) | ~deleted_session_clause(),
    ).order_by(Notification.id)
    items = list(await db.scalars(query.with_for_update(of=Notification) if lock else query))
    if not items:
        return None
    refs = tuple(item.id for item in items)
    revision = _digest([(item.id, item.session_id, item.kind, item.title, item.body, item.deduplication_key) for item in items])
    if len(items) > 1:
        kind = "Antworten" if all(item.kind == "session.response" for item in items) else "Hinweise"
        title = f"{len(items)} neue {kind}"
        names = list(dict.fromkeys(item.title for item in items))
        body = " · ".join(names[:3])[:180]
        sessions = {item.session_id for item in items}
        return Snapshot(refs[:MAX_REFS], title, title, body, "ML_READ" if len(refs) <= MAX_REFS else "",
                        revision, sessions.pop() if len(sessions) == 1 else None)
    item = items[0]
    if item.approval_id or item.kind == "question.requested":
        ref = notification_request_id(item)
        return await request_snapshot(db, owner, {ref}, lock=lock) if ref else None
    category = "ML_READ"
    fallback = "Du hast einen neuen Hinweis."
    if item.kind == "session.response" and item.session_id:
        fallback = "Eine neue Antwort ist verfügbar."
        session = await _chat(db, owner, item.session_id)
        if session and session.session_type == "chat" and not session.parent_session_id:
            latest = (await db.execute(select(Message.id, Message.role, Message.error_code, Message.generation_status)
                                      .where(Message.session_id == session.id, Message.role.in_(("user", "assistant")))
                                      .order_by(Message.created_at.desc(), Message.id.desc()).limit(1))).first()
            if (latest and latest.role == "assistant" and latest.generation_status == "completed"
                    and not latest.error_code and item.deduplication_key == f"message:{latest.id}"):
                category = "ML_MESSAGE"
                revision = _digest(revision, _session_context(session))
    body = notification_body_preview(item.body, limit=220, omit_code_blocks=True, spoken=spoken) or "Details im Chat ansehen."
    return Snapshot(refs, fallback, notification_title(item.title, item.priority)[:100], body, category,
                    revision, item.session_id)

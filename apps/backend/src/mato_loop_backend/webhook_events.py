"""Authenticated external events for explicitly mapped automations."""

import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from fastapi import APIRouter, Request, Response
from matoloop_relay_protocol.webhooks import (
    DELIVERY_ID,
    ROUTE,
    authenticated,
    delivery_id,
    parse_payload,
    read_body,
)
from sqlalchemy import select

from mato_loop_backend import relay
from mato_loop_backend.agent.session_execution import parked_runs
from mato_loop_backend.automations import ACTIVE_STATUSES, AutomationError, AutomationService
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import Automation, AutomationRun, ChatSession, Credential, UserAccount
from mato_loop_backend.notifications import NotificationDraft, NotificationService
from mato_loop_backend.security import read_credential
from mato_loop_backend.sessions.archive import active_session_clause

router = APIRouter()


def matches(payload: dict, filters: dict[str, str]) -> bool:
    return all(payload.get(key) == value for key, value in filters.items())


async def admit(route: str, identifier: str, payload: dict, *, pair: UUID | None = None,
                headers=None, body: bytes = b"") -> int:
    async with AsyncSessionFactory() as db:
        hook = await db.scalar(relay.webhook_credentials().where(
            Credential.metadata_json["route"].astext == route,
        ))
        if hook is None:
            return 404
        data = hook.metadata_json
        if pair is None:
            if data["source"] != "local":
                return 404
            if not authenticated(data["auth"], read_credential(hook)["key"].encode(), headers, body):
                return 401
        else:
            if data["source"] != "relay" or data["pair"] != str(pair):
                return 404
            current = await relay.connection(db)
            if not current or current.id != pair or not current.metadata_json["webhooksEnabled"]:
                return 404
        automation_id = UUID(hook.label)
        filters, action = data["match"], data["action"]
        if not matches(payload, filters):
            return 202
        item = await db.scalar(
            select(Automation)
            .join(ChatSession, ChatSession.id == Automation.execution_session_id)
            .join(UserAccount, UserAccount.id == Automation.user_id)
            .where(Automation.id == automation_id, Automation.enabled.is_(True),
                   UserAccount.is_active.is_(True), active_session_clause())
            .with_for_update(of=Automation)
        )
        if item is None or hook.user_id != item.user_id:
            return 202
        # Lock in the same order as edits (automation, then credential). Reject
        # a concurrent rotation, filter change or revocation before scheduling.
        current_id = await db.scalar(select(Credential.id).where(
            Credential.id == hook.id, Credential.updated_at == hook.updated_at,
            Credential.metadata_json["route"].astext == route,
        ).with_for_update(read=True))
        if current_id is None:
            return 404
        run_id = uuid5(NAMESPACE_URL, f"matoloop:webhook:{item.id}:{route}:{identifier}")
        if await db.get(AutomationRun, run_id) is not None:
            return 202
        if action == "notify":
            db.add(AutomationRun(
                id=run_id, automation_id=item.id, automation_revision=item.revision, trigger="webhook",
                definition_snapshot={"name": item.name, "task": item.task, "event": {"type": "webhook"}},
                status="completed", completed_at=datetime.now(UTC), delivery_status="delivered",
            ))
            await db.flush()
            message = payload.get("message")
            notification_id = await NotificationService.create(db, NotificationDraft(
                user_id=item.user_id, session_id=item.execution_session_id, automation_run_id=run_id,
                kind="automation.webhook", title=item.name, deduplication_key=f"webhook:{run_id}",
                body=message[:4000] if isinstance(message, str) else "Webhook empfangen.",
            ))
            await db.commit()
            if notification_id:
                await NotificationService.deliver_after_commit(notification_id)
            return 202
        pending = await db.scalar(select(AutomationRun.id).where(
            AutomationRun.automation_id == item.id,
            AutomationRun.status.in_(ACTIVE_STATUSES),
            AutomationRun.agent_run_id.is_(None) | AutomationRun.agent_run_id.not_in(parked_runs()),
        ).limit(1))
        try:
            snapshot = await AutomationService._snapshot(db, item)
        except AutomationError as exc:
            snapshot = {"name": item.name, "task": item.task, "errorCode": exc.code}
        db.add(AutomationRun(
            id=run_id, automation_id=item.id, automation_revision=item.revision, trigger="webhook",
            definition_snapshot={**snapshot, "event": {"type": "webhook", "route": route, "payload": payload}},
            status="skipped" if pending else "queued", delivery_status="not_requested",
            error_code="automation.alreadyRunning" if pending else None,
            completed_at=datetime.now(UTC) if pending else None,
        ))
        await db.commit()
        return 202


@router.post("/webhooks/{route}")
async def receive_local(route: str, request: Request) -> Response:
    if not ROUTE.fullmatch(route):
        return Response(status_code=404)
    try:
        body = await read_body(request.stream())
    except TimeoutError:
        return Response(status_code=408)
    except ValueError:
        return Response(status_code=413)
    try:
        payload = parse_payload(body)
    except (ValueError, RecursionError):
        return Response(status_code=400)
    result = await admit(route, delivery_id(request.headers), payload, headers=request.headers, body=body)
    return Response(status_code=result)


async def poll_relay() -> None:
    async with AsyncSessionFactory() as db:
        item = await relay.connection(db)
        if not item or not item.metadata_json["webhooksEnabled"]:
            return
        origin, pair, token = item.metadata_json["publicUrl"], item.id, read_credential(item)["token"]
    base = origin + "/webhook-relay/v1/deliveries"
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + token}, timeout=10, trust_env=False,
    ) as client:
        async with client.stream("GET", base) as response:
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=16384):
                raw.extend(chunk)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError("Webhook relay response exceeds its limit")
        batch = json.loads(raw)
        if not isinstance(batch, list) or len(batch) > 8:
            raise ValueError("Invalid webhook relay response")
        for event in batch:
            route, identifier = event["route"], event["id"]
            if not ROUTE.fullmatch(route) or not DELIVERY_ID.fullmatch(identifier):
                raise ValueError("Invalid webhook relay delivery")
            body = event["body"].encode()
            if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), event["digest"]):
                raise ValueError("Webhook delivery body differs from its digest")
            await admit(route, identifier, parse_payload(body), pair=pair)
            (await client.delete(f"{base}/{route}/{identifier}")).raise_for_status()

from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Form, Header, Query, Response, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.apns import (
    MAX_APNS_KEY_BYTES,
    ApnsEnvironment,
    ApnsSettings,
    ApnsSource,
    InvalidApnsKey,
    NativePushService,
    NativePushSubscriptionInput,
    effective_apns_configuration,
    save_apns_configuration,
)
from mato_loop_backend.auth.sessions import require_login_session
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.memory.service import MemoryService
from mato_loop_backend.models import (
    ChatSession,
    LoginSession,
    NativePushSubscription,
    Notification,
    QuestionRequest,
    UserAccount,
)
from mato_loop_backend.notification_content import (
    NotificationPriority,
    notification_body_preview,
    notification_title,
)
from mato_loop_backend.notifications import NotificationError, NotificationService
from mato_loop_backend.push_content import (
    DESKTOP_CONTEXT,
    MAX_REFS,
    notice_snapshot,
    pending_ids,
    request_snapshot,
)
from mato_loop_backend.security import CredentialCipher, require_admin, require_user
from mato_loop_backend.sessions.presence import (
    PUSH_IDLE_SECONDS,
    mark_user_present,
)
from mato_loop_backend.sessions.state import deleted_session_clause
from mato_loop_backend.settings import SettingsStore, WebPushSettings
from mato_loop_backend.web_push import (
    VapidKeyStore,
    WebPushConfigurationError,
    WebPushNotificationCenterTarget,
    WebPushRegistrationError,
    WebPushService,
    WebPushSubscriptionInput,
    load_effective_web_push_settings,
    validate_web_push_subject,
)

router = APIRouter(prefix="/notifications", dependencies=[Depends(require_user)])


class SessionNotificationTargetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["session"]
    session_id: UUID = Field(alias="sessionId")


class AutomationNotificationTargetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["automationRun"]
    automation_id: UUID = Field(alias="automationId")
    run_id: UUID = Field(alias="runId")


class MemoryApprovalNotificationTargetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["memoryApproval"]
    approval_id: UUID = Field(alias="approvalId")
    session_id: UUID | None = Field(default=None, alias="sessionId")


class NotificationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    priority: NotificationPriority = "normal"
    title: str
    body: str | None
    target: SessionNotificationTargetResponse | AutomationNotificationTargetResponse | MemoryApprovalNotificationTargetResponse | None
    read_at: datetime | None = Field(alias="readAt")
    created_at: datetime = Field(alias="createdAt")


class NotificationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[NotificationResponse]
    next_cursor: str | None = Field(alias="nextCursor")
    unread_count: int = Field(alias="unreadCount")


class NotificationReadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notification: NotificationResponse | None
    unread_count: int = Field(alias="unreadCount")


class NotificationsReadAllResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated_count: int = Field(alias="updatedCount")
    unread_count: int = Field(alias="unreadCount")


class WebPushConfigResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    configured: bool
    public_key: str | None = Field(alias="publicKey")


class WebPushSettingsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    configured: bool
    contact_email: str | None = Field(alias="contactEmail")


def _notification_payload(item: Notification) -> NotificationResponse:
    automation = item.automation_run.automation if item.automation_run is not None else None
    return NotificationResponse(
        id=item.id,
        kind=item.kind,
        priority=item.priority or "normal",
        title=notification_title(item.title, item.priority),
        body=notification_body_preview(item.body, limit=500 if item.kind == "session.response" else 4_000),
        target=(
            MemoryApprovalNotificationTargetResponse(
                type="memoryApproval", approvalId=item.approval_id, sessionId=item.session_id,
            )
            if item.kind == "memory.approval" and item.approval_id is not None
            else SessionNotificationTargetResponse(type="session", sessionId=item.session_id)
            if item.session_id is not None
            else AutomationNotificationTargetResponse(
                type="automationRun",
                automationId=automation.id,
                runId=item.automation_run_id,
            )
            if automation is not None and item.automation_run_id is not None
            else None
        ),
        readAt=item.read_at,
        createdAt=item.created_at,
    )


def _encode_cursor(user_id: UUID, created_at: datetime, notification_id: UUID) -> str:
    value = json.dumps(
        [str(user_id), created_at.isoformat(), str(notification_id)], separators=(",", ":")
    ).encode()
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _decode_cursor(value: str, user_id: UUID) -> tuple[datetime, UUID]:
    try:
        decoded = base64.b64decode(
            value + "=" * (-len(value) % 4), altchars=b"-_", validate=True
        )
        payload = json.loads(decoded)
        if not (
            isinstance(payload, list)
            and len(payload) == 3
            and all(isinstance(item, str) for item in payload)
            and UUID(payload[0]) == user_id
        ):
            raise ValueError
        created_at = datetime.fromisoformat(payload[1])
        if created_at.tzinfo is None:
            raise ValueError
        return created_at, UUID(payload[2])
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ApiError(400, "validation.invalid", field="cursor") from exc


class NotificationPresenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: UUID = Field(alias="clientId")
    session_id: UUID | None = Field(default=None, alias="sessionId")
    active: bool = True
    push_seconds: int | None = Field(default=None, ge=0, le=PUSH_IDLE_SECONDS, alias="pushSeconds")


@router.put("/presence", status_code=status.HTTP_204_NO_CONTENT)
async def mark_notification_presence(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    payload: NotificationPresenceRequest | None = None,
    client: Annotated[str | None, Header(alias="X-MatoLoop-Client")] = None,
) -> Response:
    if payload and payload.session_id is not None and await db.scalar(select(ChatSession.id).where(
        ChatSession.id == payload.session_id, ChatSession.user_id == user.id,
    )) is None:
        raise ApiError(404, "session.notFound")
    if payload is not None:
        changed = mark_user_present(
            user.id, client_id=payload.client_id, session_id=payload.session_id,
            active=payload.active, push_seconds=payload.push_seconds, ios=client == "ios",
        )
    else:
        changed = mark_user_present(user.id)
    if changed:
        NotificationService.push_block_changed(user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/push/config", response_model=WebPushConfigResponse)
async def get_web_push_config(
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> WebPushConfigResponse:
    store = VapidKeyStore()
    try:
        settings = await load_effective_web_push_settings(db)
        public_key = store.public_key()
        if settings.legacy and settings.enabled and public_key is None:
            public_key = store.ensure_key()
        configured = bool(
            settings.subject
            and settings.allowed_origins
            and public_key
            and validate_web_push_subject(settings.subject)
        )
    except (ValueError, WebPushConfigurationError) as exc:
        raise ApiError(503, "webPush.unavailable") from exc
    return WebPushConfigResponse(
        enabled=settings.enabled and configured,
        configured=configured,
        publicKey=public_key,
    )


async def _web_push_settings_payload(db: AsyncSession) -> WebPushSettingsResponse:
    stored = await SettingsStore.load_optional(db, WebPushSettings)
    effective = await load_effective_web_push_settings(db)
    try:
        public_key = VapidKeyStore().public_key()
        configured = bool(
            effective.subject
            and effective.allowed_origins
            and public_key
            and validate_web_push_subject(effective.subject)
        )
    except (ValueError, WebPushConfigurationError):
        configured = False
    contact_email = stored.contact_email if stored else None
    if stored is None and effective.subject and effective.subject.startswith("mailto:"):
        contact_email = effective.subject.removeprefix("mailto:")
    return WebPushSettingsResponse(
        enabled=stored.enabled if stored else effective.enabled,
        configured=configured,
        contactEmail=contact_email,
    )


@router.get("/push/settings", response_model=WebPushSettingsResponse)
async def get_web_push_settings(
    _admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> WebPushSettingsResponse:
    return await _web_push_settings_payload(db)


@router.put("/push/settings", response_model=WebPushSettingsResponse)
async def update_web_push_settings(
    payload: WebPushSettings,
    _admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> WebPushSettingsResponse:
    if payload.enabled and payload.contact_email is None:
        raise ApiError(422, "validation.required", field="contactEmail")
    if payload.contact_email is not None:
        try:
            VapidKeyStore().ensure_key()
        except WebPushConfigurationError as exc:
            raise ApiError(503, "webPush.unavailable") from exc
    await SettingsStore.save(db, payload)
    await db.commit()
    return await _web_push_settings_payload(db)


@router.put("/push/subscriptions/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def put_web_push_subscription(
    device_id: UUID,
    payload: WebPushSubscriptionInput,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    try:
        await WebPushService.register(
            db, user_id=user.id, device_id=device_id, subscription=payload
        )
        await db.commit()
    except WebPushConfigurationError as exc:
        await db.rollback()
        raise ApiError(503, "webPush.disabled") from exc
    except WebPushRegistrationError as exc:
        await db.rollback()
        raise ApiError(422, "validation.invalid", field="endpoint") from exc
    except IntegrityError as exc:
        await db.rollback()
        raise ApiError(409, "webPush.subscriptionConflict") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/push/subscriptions/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_web_push_subscription(
    device_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    await WebPushService.delete(db, user_id=user.id, device_id=device_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class NativePushStatusResponse(BaseModel):
    source: ApnsSource
    team_id: str | None = Field(alias="teamId")
    key_id: str | None = Field(alias="keyId")
    enabled: bool
    configured: bool
    invalid: bool
    environment: ApnsEnvironment | None
    topic: str | None
    registered_devices: int = Field(alias="registeredDevices")


class NativePushTestResponse(BaseModel):
    attempted: int
    accepted: int


@router.get("/native-push/status", response_model=NativePushStatusResponse)
async def get_native_push_status(
    admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> NativePushStatusResponse:
    config = await effective_apns_configuration(db)
    delivery = await NativePushService.prepare_delivery(admin.id, config)
    return NativePushStatusResponse(
        source=config.source,
        teamId=config.settings.team_id if config.settings else None,
        keyId=config.settings.key_id if config.settings else None,
        enabled=config.settings.enabled if config.settings else False,
        configured=config.key is not None,
        invalid=config.invalid,
        environment=config.settings.environment if config.settings else None,
        topic=config.settings.topic if config.settings else None,
        registeredDevices=len(delivery.subscription_ids) if delivery else 0,
    )


@router.put("/native-push/settings", response_model=NativePushStatusResponse)
async def put_native_push_settings(
    admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    settings: Annotated[str, Form()],
    file: UploadFile | None = None,
) -> NativePushStatusResponse:
    try:
        parsed = ApnsSettings.model_validate_json(settings)
    except ValidationError:
        raise ApiError(422, "nativePush.invalidSettings") from None
    try:
        if file and not (file.filename or "").lower().endswith(".p8"):
            raise InvalidApnsKey
        upload = await file.read(MAX_APNS_KEY_BYTES + 1) if file else None
        await save_apns_configuration(db, parsed, upload)
        await db.commit()
    except InvalidApnsKey:
        raise ApiError(422, "nativePush.invalidKey") from None
    except (OSError, ValueError, SQLAlchemyError):
        await db.rollback()
        raise ApiError(503, "nativePush.unavailable") from None
    return await get_native_push_status(admin, db)


@router.post("/native-push/test", response_model=NativePushTestResponse)
async def send_native_push_test(
    admin: Annotated[UserAccount, Depends(require_admin)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> NativePushTestResponse:
    config = await effective_apns_configuration(db)
    if not config.available:
        raise ApiError(503, "nativePush.unavailable")
    delivery = await NativePushService.prepare_delivery(admin.id, config)
    if delivery is None:
        raise ApiError(409, "nativePush.noDevices")
    result = await NativePushService.send(delivery, WebPushNotificationCenterTarget(type="actions"), test=True)
    if result.accepted == 0:
        raise ApiError(502, "nativePush.testFailed")
    return NativePushTestResponse(attempted=result.attempted, accepted=result.accepted)


@router.put("/native-push/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def put_native_push_subscription(
    payload: NativePushSubscriptionInput,
    login: Annotated[LoginSession, Depends(require_login_session)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    config = await effective_apns_configuration(db)
    if not config.available or config.settings is None or config.settings.environment != payload.environment:
        raise ApiError(503, "nativePush.unavailable")
    try:
        subscription_id = await NativePushService.register(db, login=login, subscription=payload, settings=config.settings)
        await db.commit()
    except (OSError, ValueError, SQLAlchemyError):
        await db.rollback()
        raise ApiError(503, "nativePush.unavailable") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers={
        "X-MatoLoop-Push-Subscription": str(subscription_id), "X-MatoLoop-Push-Version": "1",
    })


@router.delete("/native-push/subscriptions", status_code=status.HTTP_204_NO_CONTENT)
async def delete_native_push_subscription(
    payload: NativePushSubscriptionInput,
    login: Annotated[LoginSession, Depends(require_login_session)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    try:
        await NativePushService.remove(db, login=login, subscription=payload)
        await db.commit()
    except (OSError, ValueError, SQLAlchemyError):
        await db.rollback()
        raise ApiError(503, "nativePush.unavailable") from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class PushSync(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    subscription: UUID
    refs: set[UUID] = Field(max_length=1024)


class PushState(BaseModel):
    unread: int
    active: list[UUID]


class NotificationAction(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    refs: set[UUID] = Field(min_length=1, max_length=MAX_REFS)
    ticket: Annotated[SecretStr, Field(min_length=1, max_length=96)]
    action: Literal["reply", "read", "yes", "no", "answer", "option1", "option2", "option3",
                    "allow_once", "allow_session", "approve", "deny"]
    text: SecretStr | None = Field(default=None, max_length=20_000)


class PushAction(NotificationAction):
    subscription: UUID


async def _push_device(db: AsyncSession, login: LoginSession, device_id: UUID, *, lock=False) -> NativePushSubscription:
    query = select(NativePushSubscription).where(
        NativePushSubscription.id == device_id, NativePushSubscription.login_session_id == login.id,
    )
    device = await db.scalar(query.with_for_update(read=True) if lock else query)
    if device is None:
        raise ApiError(409, "nativePush.unavailable")
    return device


@router.post("/native-push/subscriptions/state")
async def push_state(
    payload: PushSync, login: Annotated[LoginSession, Depends(require_login_session)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> PushState:
    await _push_device(db, login, payload.subscription)
    active = set()
    if payload.refs:
        active = await pending_ids(db, login.user_id, payload.refs)
        active.update(await db.scalars(select(Notification.id).outerjoin(ChatSession).where(
            Notification.id.in_(payload.refs), Notification.user_id == login.user_id, Notification.read_at.is_(None),
            Notification.session_id.is_(None) | ~deleted_session_clause(),
        )))
    return PushState(unread=await NotificationService.unread_count(db, login.user_id), active=list(active))


@router.post("/native-push/subscriptions/action", status_code=status.HTTP_204_NO_CONTENT)
async def push_action(
    payload: PushAction, login: Annotated[LoginSession, Depends(require_login_session)],
    user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    device = await _push_device(db, login, payload.subscription, lock=True)
    config = await effective_apns_configuration(db)
    if not config.available or not config.settings or (config.settings.environment, config.settings.topic) != (
        device.environment, device.topic,
    ):
        raise ApiError(409, "nativePush.unavailable")
    cipher = CredentialCipher()
    key = cipher.decrypt(device.encrypted_token).get("previewKey")
    return await _apply_notification_action(payload, user, db, cipher, device.id, key)


@router.post("/desktop/action", status_code=status.HTTP_204_NO_CONTENT)
async def desktop_action(
    payload: NotificationAction, login: Annotated[LoginSession, Depends(require_login_session)],
    user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)],
) -> Response:
    if login.user_id != user.id or len(payload.refs) != 1:
        raise ApiError(409, "http.conflict")
    return await _apply_notification_action(payload, user, db, CredentialCipher(), login.id, DESKTOP_CONTEXT)


async def _apply_notification_action(
    payload: NotificationAction, user: UserAccount, db: AsyncSession, cipher: CredentialCipher,
    identity: UUID, key: str,
) -> Response:
    from mato_loop_backend.api.routes import approvals, questions, sessions
    from mato_loop_backend.sessions.contracts import SendMessageRequest

    action = payload.action
    text = payload.text.get_secret_value().strip() if payload.text is not None else ""
    if (action in {"answer", "reply"}) != bool(text):
        raise ApiError(422, "validation.invalid", field="text")
    if action in {"read", "reply"}:
        # Match the order of the normal send/read paths and serialize duplicate replies.
        await db.scalar(select(UserAccount.id).where(UserAccount.id == user.id).with_for_update())
        if action == "reply":
            if len(payload.refs) != 1:
                raise ApiError(422, "validation.invalid", field="refs")
            session_id = select(Notification.session_id).where(
                Notification.id.in_(payload.refs), Notification.user_id == user.id,
            ).scalar_subquery()
            await db.scalar(select(ChatSession.id).where(ChatSession.id == session_id).with_for_update())
        snapshot = await notice_snapshot(db, user.id, payload.refs, lock=True)
    else:
        if len(payload.refs) != 1:
            raise ApiError(422, "validation.invalid", field="refs")
        snapshot = await request_snapshot(db, user.id, payload.refs, lock=True)
    if not snapshot or set(snapshot.refs) != payload.refs or not snapshot.accepts(
        cipher, identity, key, action, payload.ticket.get_secret_value(),
    ):
        raise ApiError(409, "http.conflict")
    ref = snapshot.refs[0]
    is_approval = snapshot.approval_id is not None
    if action not in {"reply", "read"} and snapshot.category != "ML_APPROVAL_MEMORY":
        # Only the matching request notice is consumed with the decision. A reminder
        # may not have a notice at all when the original chat was already visible.
        prefix = "approval" if is_approval else "question"
        notice = await db.scalar(select(Notification).where(
            Notification.user_id == user.id, Notification.deduplication_key == f"{prefix}:{ref}",
            Notification.kind == f"{prefix}.requested",
        ).with_for_update())
        if notice is not None:
            await db.delete(notice)
    if is_approval:
        await approvals.decide_approval(ref, approvals.ApprovalDecisionRequest(
            decision=action, expected_revision=snapshot.draft_revision if action.startswith("allow_") else None,
        ), user, db)
    elif action in {"yes", "no", "answer", "option1", "option2", "option3"}:
        question = (await db.get(QuestionRequest, ref, with_for_update=True)).questions[0]
        if action.startswith("option"):
            # The ticket binds the original option order and category (including its size).
            text = question["options"][int(action[-1]) - 1]["label"]
        elif action != "answer":
            labels = {"ja", "yes"} if action == "yes" else {"nein", "no"}
            text = next(option["label"] for option in question["options"] if option["label"].casefold() in labels)
        await questions.answer_question(ref, questions.QuestionAnswerRequest(answers={question["id"]: [text]}), user, db)
    else:
        for notice in snapshot.refs:
            await NotificationService.mark_read(db, user.id, notice)
        if action == "reply":
            # One run per source notice, even across two phones or a lost response.
            await sessions.send_message(snapshot.session_id, SendMessageRequest(
                content=text, run_id=uuid5(ref, "MatoLoop.push.reply"),
            ), user, db, client="ios" if isinstance(payload, PushAction) else None)
        else:
            await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
    cursor: str | None = None,
) -> NotificationListResponse:
    decoded_cursor = _decode_cursor(cursor, user.id) if cursor else None
    if await MemoryService.reconcile_approvals(db, owner_id=user.id):
        await db.commit()
    rows = await NotificationService.list_page(
        db, user.id, page_size=page_size, cursor=decoded_cursor
    )
    page = rows[:page_size]
    return NotificationListResponse(
        items=[_notification_payload(item) for item in page],
        nextCursor=(
            _encode_cursor(user.id, page[-1].created_at, page[-1].id)
            if len(rows) > page_size
            else None
        ),
        unreadCount=await NotificationService.unread_count(db, user.id),
    )


@router.post("/read-all", response_model=NotificationsReadAllResponse)
async def mark_all_notifications_read(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> NotificationsReadAllResponse:
    updated_count = await NotificationService.mark_all_read(db, user.id)
    unread_count = await NotificationService.unread_count(db, user.id)
    await db.commit()
    return NotificationsReadAllResponse(
        updatedCount=updated_count,
        unreadCount=unread_count,
    )


@router.post("/{notification_id}/read", response_model=NotificationReadResponse)
async def mark_notification_read(
    notification_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> NotificationReadResponse:
    item = await NotificationService.mark_read(db, user.id, notification_id)
    unread_count = await NotificationService.unread_count(db, user.id)
    await db.commit()
    return NotificationReadResponse(
        notification=_notification_payload(item) if item is not None else None,
        unreadCount=unread_count,
    )


@router.delete("/{notification_id}")
async def delete_notification(
    notification_id: UUID,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict[str, int]:
    try:
        await NotificationService.delete(db, user.id, notification_id)
    except NotificationError as exc:
        raise ApiError(404, exc.code) from exc
    unread_count = await NotificationService.unread_count(db, user.id)
    await db.commit()
    return {"unreadCount": unread_count}

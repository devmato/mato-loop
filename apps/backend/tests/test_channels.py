import asyncio
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from telegram import (
    CallbackQuery,
    Chat,
    Update,
    User,
)
from telegram import (
    Message as TelegramMessage,
)

from mato_loop_backend.api.routes import channels as routes
from mato_loop_backend.media.attachments import AttachmentInput
from mato_loop_backend.messaging import sessions as channel_sessions
from mato_loop_backend.messaging import telegram
from mato_loop_backend.messaging.approvals import (
    build_approval_payload,
    decode_approval_callback,
)
from mato_loop_backend.messaging.endpoints import endpoint_payload
from mato_loop_backend.messaging.policy import channel_provider_allowed
from mato_loop_backend.messaging.questions import (
    MessagingQuestionEnvelope,
    QuestionInteraction,
    QuestionInteractionResult,
    decode_question_callback,
    encode_question_callback,
)
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    MessagingEndpoint,
    MessagingInbox,
    MessagingOutbox,
    QuestionRequest,
    UserAccount,
)
from mato_loop_backend.settings import ChannelSettings, InstanceLimits


def _admin() -> UserAccount:
    return UserAccount(
        id=uuid4(),
        username="admin",
        password_hash="hash",
        is_admin=True,
        is_active=True,
    )


@pytest.mark.parametrize("global_switch", [False, True])
async def test_admin_disables_channels_and_pending_delivery(monkeypatch, global_switch) -> None:
    db = AsyncMock(spec=AsyncSession)
    settings = ChannelSettings(enabled=True)
    load = AsyncMock(return_value=settings)
    save = AsyncMock()
    monkeypatch.setattr(routes.SettingsStore, "load", load)
    monkeypatch.setattr(routes.SettingsStore, "save", save)

    if global_switch:
        result = await routes.update_channel_settings(routes.ChannelSettingsRequest(enabled=False), _admin(), db)
    else:
        result = await routes.update_channel_provider(
            "telegram", routes.ChannelProviderRequest(allowed=False), _admin(), db
        )

    assert result["enabled" if global_switch else "allowed"] is False
    assert settings.allowed_providers == ({"telegram"} if global_switch else set())
    updates = [call.args[0] for call in db.execute.await_args_list if getattr(call.args[0], "is_update", False)]
    assert [statement.compile().params for statement in updates] == [
        {"delivery_channel_type": "app", "delivery_endpoint_id": None, "delivery_destination": None, "delivery_status_1": "pending", **({} if global_switch else {"provider_1": "telegram"})},
        {"status": "failed", "processing_at": None, "next_attempt_at": None, "error_code": "channel.providerDisabled", "status_1": ["pending", "processing"], **({} if global_switch else {"provider_1": "telegram"})},
    ]
    save.assert_awaited_once_with(db, settings)
    db.commit.assert_awaited_once()


@pytest.mark.parametrize(("settings", "expected"), [
    (ChannelSettings(), False),
    (ChannelSettings(enabled=True), True),
    (ChannelSettings(enabled=True, allowed_providers=set()), False),
])
async def test_channel_policy_requires_global_and_provider_enablement(monkeypatch, settings, expected):
    monkeypatch.setattr(routes.SettingsStore, "load", AsyncMock(return_value=settings))
    assert await channel_provider_allowed(AsyncMock(spec=AsyncSession), "telegram") is expected


def test_channel_endpoint_payload_has_no_integration_fields() -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        external_handle="private_bot",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    payload = endpoint_payload(endpoint)

    assert payload["provider"] == "telegram"
    assert payload["externalHandle"] == "private_bot"
    assert "integrationType" not in payload
    assert "providerType" not in payload


def test_telegram_normalizes_private_approval_callback() -> None:
    approval_id = uuid4()
    sender = User(id=456, first_name="Test", is_bot=False)
    chat = Chat(id=123, type="private")
    message = TelegramMessage(message_id=789, date=datetime.now(UTC), chat=chat)
    callback = CallbackQuery(
        id="callback-1",
        from_user=sender,
        chat_instance="instance",
        message=message,
        data=telegram.encode_approval_callback(approval_id, "deny"),
    )

    payload = telegram._normalized_update(Update(1, callback_query=callback))

    assert payload is not None
    assert payload["type"] == "callback_action"
    assert payload["chatId"] == "123"
    assert payload["userId"] == "456"
    assert payload["sourceMessageId"] == "789"
    assert decode_approval_callback(payload["callbackData"]) == (approval_id, "deny")


async def test_telegram_callback_resolves_through_shared_approval_service(
    monkeypatch,
) -> None:
    approval_id = uuid4()
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    inbox = MessagingInbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        external_event_id="1",
        payload={
            "type": "callback_action",
            "chatId": "789",
            "userId": "456",
            "callbackQueryId": "callback-1",
            "callbackData": telegram.encode_approval_callback(approval_id, "deny"),
            "sourceMessageId": "42",
            "text": "",
            "media": [],
        },
        status="processing",
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [inbox, endpoint, inbox, endpoint]
    db.scalar.side_effect = [user, endpoint]

    resolve = AsyncMock(return_value={"status": "denied", "decision": "deny"})
    answer = AsyncMock()
    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "resolve_approval_action", resolve)
    monkeypatch.setattr(telegram, "_answer_approval_callback", answer)

    assert await telegram.process_inbox(inbox.id) is None

    resolve.assert_awaited_once_with(db, endpoint, approval_id, "deny", "42")
    answer.assert_awaited_once_with(
        "token",
        "callback-1",
        "789",
        "42",
        "Freigabe abgelehnt.",
        remove_buttons=True,
    )
    assert inbox.status == "completed"


async def test_telegram_callback_resolves_question_interaction(monkeypatch) -> None:
    question_id = uuid4()
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    inbox = MessagingInbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        external_event_id="1",
        payload={
            "type": "callback_action",
            "chatId": "789",
            "userId": "456",
            "callbackQueryId": "callback-1",
            "callbackData": encode_question_callback(
                question_id, QuestionInteraction(action="select", optionIndex=0)
            ),
            "sourceMessageId": "42",
            "text": "",
            "media": [],
        },
        status="processing",
    )
    envelope = MessagingQuestionEnvelope.model_validate(
        {
            "kind": "question",
            "version": 1,
            "questionId": question_id,
            "sessionId": uuid4(),
            "runId": uuid4(),
            "questions": [
                {
                    "id": "format",
                    "type": "single_choice",
                    "header": "Format",
                    "question": "Welches Format?",
                    "options": [{"label": "Kurz"}, {"label": "Ausführlich"}],
                }
            ],
        }
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [inbox, endpoint, inbox, endpoint]
    db.scalar.side_effect = [user, endpoint]

    result = QuestionInteractionResult(
        status="pending", envelope=envelope, changed=True, finalized=False
    )
    async def process_interaction(*_args):
        inbox.status = "completed"
        return result, "Auswahl aktualisiert."

    process = AsyncMock(side_effect=process_interaction)
    update = AsyncMock(return_value=None)
    track = AsyncMock()
    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "_process_question_interaction", process)
    monkeypatch.setattr(telegram, "_update_question_message", update)
    monkeypatch.setattr(telegram, "_track_question_messages", track)

    assert await telegram.process_inbox(inbox.id) is None

    interaction = process.await_args.args[4]
    assert interaction.action == "select"
    assert interaction.option_index == 0
    assert process.await_args.args[5] == "42"
    update.assert_awaited_once_with(
        "token",
        "789",
        "42",
        result,
        callback_query_id="callback-1",
        response="Auswahl aktualisiert.",
    )
    track.assert_awaited_once_with(db, question_id, "42", None)
    assert inbox.status == "completed"


@pytest.mark.parametrize(
    ("question_count", "follow_up_action", "expected_status", "expected_response"),
    [
        (1, "submit", "answered", "Antworten gesendet."),
        (2, "next", "pending", "Auswahl aktualisiert."),
    ],
)
async def test_telegram_single_choice_advances_without_an_extra_tap(
    monkeypatch,
    question_count,
    follow_up_action,
    expected_status,
    expected_response,
) -> None:
    question_id = uuid4()
    first_result = SimpleNamespace(
        envelope=SimpleNamespace(current_index=0, questions=[None] * question_count)
    )
    final_result = SimpleNamespace(status=expected_status)
    inbox = SimpleNamespace(
        id=uuid4(), status="processing", payload={"type": "callback_action"}
    )
    endpoint = SimpleNamespace(id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [inbox, endpoint]
    resolve = AsyncMock(side_effect=[first_result, final_result])
    monkeypatch.setattr(telegram, "resolve_question_interaction", resolve)

    result, response = await telegram._process_question_interaction(
        db,
        inbox,
        endpoint,
        question_id,
        QuestionInteraction(action="select", optionIndex=0),
        "42",
    )

    assert result == final_result
    assert response == expected_response
    assert [call.args[3].action for call in resolve.await_args_list] == [
        "select",
        follow_up_action,
    ]
    assert inbox.status == "completed"


async def test_telegram_direct_reply_answers_question_text(monkeypatch) -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    inbox = MessagingInbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        external_event_id="1",
        payload={
            "type": "message",
            "chatId": "789",
            "userId": "456",
            "messageId": "43",
            "replyToMessageId": "42",
            "text": "Mein Format",
            "media": [],
        },
        status="processing",
    )
    source = MessagingOutbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        destination="789",
        deduplication_key=f"question:{uuid4()}",
        payload={},
        status="delivered",
        external_message_ids=["41", "42"],
    )
    envelope = MessagingQuestionEnvelope.model_validate(
        {
            "kind": "question",
            "version": 1,
            "questionId": uuid4(),
            "sessionId": uuid4(),
            "runId": uuid4(),
            "questions": [
                {
                    "id": "note",
                    "type": "free_text",
                    "header": "Hinweis",
                    "question": "Welcher Hinweis?",
                }
            ],
        }
    )
    source.payload = envelope.model_dump(mode="json", by_alias=True)
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [inbox, endpoint, inbox, endpoint]
    db.scalar.side_effect = [user, endpoint, source]

    result = QuestionInteractionResult(
        status="pending", envelope=envelope, changed=True, finalized=False
    )
    async def process_interaction(*_args):
        inbox.status = "completed"
        return result, "Auswahl aktualisiert."

    process = AsyncMock(side_effect=process_interaction)
    update = AsyncMock(return_value=None)
    track = AsyncMock()
    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "_process_question_interaction", process)
    monkeypatch.setattr(telegram, "_update_question_message", update)
    monkeypatch.setattr(telegram, "_track_question_messages", track)

    assert await telegram.process_inbox(inbox.id) is None

    interaction = process.await_args.args[4]
    assert interaction.action == "text"
    assert interaction.text == "Mein Format"
    assert process.await_args.args[5] == "42"
    update.assert_awaited_once_with("token", "789", "41", result)
    track.assert_awaited_once_with(db, envelope.question_id, "41", None)
    assert inbox.status == "completed"


async def test_telegram_force_reply_prompts_for_question_text() -> None:
    envelope = MessagingQuestionEnvelope.model_validate(
        {
            "kind": "question",
            "version": 1,
            "questionId": uuid4(),
            "sessionId": uuid4(),
            "runId": uuid4(),
            "questions": [
                {
                    "id": "note",
                    "type": "free_text",
                    "header": "Hinweis",
                    "question": "Welcher Hinweis?",
                    "placeholder": "Hier antworten",
                }
            ],
        }
    )
    bot = AsyncMock()
    bot.send_message.return_value = SimpleNamespace(message_id=43)

    assert await telegram._send_question_reply_prompt(bot, "789", envelope) == "43"

    sent = bot.send_message.await_args.kwargs
    assert sent["chat_id"] == "789"
    assert sent["text"] == "Antwort eingeben:"
    assert isinstance(sent["reply_markup"], telegram.ForceReply)
    assert sent["reply_markup"].input_field_placeholder == "Hier antworten"
    assert [
        button.text
        for row in telegram._question_markup(envelope).inline_keyboard
        for button in row
    ] == ["Ablehnen"]

    answered = MessagingQuestionEnvelope.model_validate(
        {
            **envelope.model_dump(mode="json", by_alias=True),
            "answers": {"note": ["Kaffee"]},
        }
    )
    bot.send_message.reset_mock()
    assert await telegram._send_question_reply_prompt(bot, "789", answered) is None
    bot.send_message.assert_not_awaited()
    assert [
        button.text
        for row in telegram._question_markup(answered).inline_keyboard
        for button in row
    ] == ["Antworten senden", "Ablehnen"]

    custom_choice = MessagingQuestionEnvelope.model_validate(
        {
            **envelope.model_dump(mode="json", by_alias=True),
            "questions": [
                {
                    "id": "format",
                    "type": "single_choice",
                    "header": "Format",
                    "question": "Welches Format?",
                    "options": [{"label": "Kurz"}, {"label": "Ausführlich"}],
                    "allow_custom": True,
                }
            ],
            "awaitingText": True,
        }
    )
    bot.send_message.reset_mock()
    assert await telegram._send_question_reply_prompt(bot, "789", custom_choice) == "43"
    assert (
        bot.send_message.await_args.kwargs["reply_markup"].input_field_placeholder
        == "Antwort eingeben"
    )


async def test_telegram_unbound_text_during_question_gets_direct_guidance(
    monkeypatch,
) -> None:
    session_id = uuid4()
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
        current_session_id=session_id,
    )
    inbox = MessagingInbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        external_event_id="1",
        payload={
            "type": "message",
            "chatId": "789",
            "userId": "456",
            "messageId": "43",
            "replyToMessageId": None,
            "text": "Kaffee",
            "media": [],
        },
        status="processing",
        attempts=1,
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [inbox, endpoint]
    db.scalar.side_effect = [user, endpoint, uuid4()]

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )

    assert await telegram.process_inbox(inbox.id) is None

    guidance = db.add.call_args.args[0]
    assert guidance.payload["text"] == (
        "Bitte nutze das eingeblendete Antwortfeld oder Telegrams Funktion "
        "„Antworten“ an der Fragen-Nachricht."
    )
    assert inbox.status == "completed"
    assert inbox.attempts == 1


async def test_telegram_poll_releases_database_session_before_network(monkeypatch) -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = endpoint

    class SessionContext:
        closed = False

        async def __aenter__(self):
            return db

        async def __aexit__(self, *_args):
            self.closed = True

    session = SessionContext()

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_updates(self, **kwargs):
            assert session.closed is True
            assert kwargs["allowed_updates"] == ["message", "callback_query"]
            return ()

        async def set_my_commands(self, commands, **_kwargs):
            assert session.closed is True
            assert "git_review" in {item.command for item in commands}

    ingest = AsyncMock()
    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: session)
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())
    monkeypatch.setattr(telegram, "_ingest_updates", ingest)

    await telegram._poll(endpoint.id, "worker")

    ingest.assert_awaited_once_with(endpoint.id, "worker", ())


async def test_telegram_probe_has_a_bounded_timeout(monkeypatch) -> None:
    class SlowBot:
        async def __aenter__(self):
            await asyncio.sleep(1)

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(telegram, "PROBE_TIMEOUT_SECONDS", 0.001)
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: SlowBot())

    with pytest.raises(telegram.TelegramServiceError) as exc_info:
        await telegram.probe_bot("token")

    assert exc_info.value.code == "channel.unavailable"


async def test_telegram_connection_test_releases_database_before_probe(monkeypatch) -> None:
    owner_id = uuid4()
    endpoint = SimpleNamespace(
        credential_id=uuid4(),
        external_identity="123",
        external_handle=None,
    )
    rolled_back = False

    class User:
        @property
        def id(self):
            if rolled_back:
                raise AssertionError("user was accessed after rollback")
            return owner_id

    db = AsyncMock(spec=AsyncSession)

    async def rollback():
        nonlocal rolled_back
        rolled_back = True

    async def probe(_token):
        assert rolled_back is True
        return "123", "private_bot"

    db.rollback.side_effect = rollback
    monkeypatch.setattr(routes, "_ensure_available", AsyncMock())
    monkeypatch.setattr(routes, "_owned", AsyncMock(return_value=endpoint))
    monkeypatch.setattr(routes, "load_credential", AsyncMock(return_value=object()))
    monkeypatch.setattr(routes, "read_credential", Mock(return_value={"token": "token"}))
    monkeypatch.setattr(routes, "probe_bot", probe)

    assert await routes.test_telegram_endpoint(uuid4(), User(), db) == {"ok": True}
    assert endpoint.external_handle == "private_bot"
    db.commit.assert_awaited_once()


async def test_telegram_voice_download_preserves_original_and_marks_recording(
    monkeypatch,
) -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
    )
    source = b"telegram voice"
    attachment = AttachmentInput(
        data=source,
        mime_type="audio/ogg",
        filename="voice.ogg",
        kind="audio",
    )
    db = AsyncMock(spec=AsyncSession)

    class RemoteFile:
        async def download_as_bytearray(self):
            return bytearray(source)

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_file(self, _file_id):
            assert db.commit.await_count == 1
            return RemoteFile()

    monkeypatch.setattr(
        telegram.SettingsStore, "load", AsyncMock(return_value=InstanceLimits())
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())
    monkeypatch.setattr(telegram, "classify_attachment", Mock(return_value=attachment))
    attachments = await telegram._download_media(
        db,
        endpoint,
        [
            {
                "fileId": "file-1",
                "fileSize": len(source),
                "filename": "voice.ogg",
                "mimeType": "audio/ogg",
                "kind": "voice",
            }
        ],
    )

    assert len(attachments) == 1
    assert attachments[0].data == source
    assert attachments[0].mime_type == "audio/ogg"
    assert attachments[0].metadata == {"voiceMessage": True}


@pytest.mark.parametrize("binding", ["selected", "personal", "missing", "archived"])
async def test_telegram_forwards_voice_attachment_and_unchanged_text(monkeypatch, binding) -> None:
    text = "" if binding == "personal" else "Öffne die Session Planung."
    session = ChatSession(
        id=uuid4(), user_id=uuid4(), title="Test", session_type="chat"
    )
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=session.user_id,
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
        current_session_id=session.id,
    )
    inbox = MessagingInbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        external_event_id="1",
        payload={
            "type": "message",
            "chatId": "789",
            "userId": "456",
            "text": text,
            "media": [{"kind": "voice"}],
        },
        status="processing",
    )
    user = UserAccount(
        id=session.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    run = AgentRun(id=inbox.id, session_id=session.id, input_message_id=uuid4())
    db = AsyncMock(spec=AsyncSession)
    if binding == "personal":
        endpoint.current_session_id = None
        db.get.side_effect = [inbox, endpoint, None, user]
        db.scalar.side_effect = [user, endpoint, user, endpoint, inbox]
    else:
        db.get.side_effect = [inbox, endpoint, None, inbox, endpoint]
        db.scalar.side_effect = [user, endpoint, None, None if binding == "missing" else session,
                                 *([] if binding == "missing" else [False]), user, endpoint, inbox]

    start = AsyncMock(return_value=run)
    if binding == "archived":
        start.side_effect = telegram.AgentRunError("session.archived")
    personal_chat = AsyncMock(return_value=session)
    attachments = [AttachmentInput(
        b"original", "audio/ogg", "voice.ogg", "audio", {"voiceMessage": True}
    )]
    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        telegram, "_download_media", AsyncMock(return_value=attachments)
    )
    monkeypatch.setattr(channel_sessions.AgentRuntime, "start", start)
    monkeypatch.setattr(channel_sessions, "ensure_personal_chat", personal_chat)

    result = await telegram.process_inbox(inbox.id)
    if binding in {"missing", "archived"}:
        assert inbox.error_code == ("session.notFound" if binding == "missing" else "session.archived")
        personal_chat.assert_not_awaited()
        return
    assert result == run.id
    assert start.await_args.args[2] == text
    assert start.await_args.kwargs["attachments"] is attachments
    assert start.await_args.kwargs["source_endpoint_id"] == endpoint.id
    if binding == "personal":
        personal_chat.assert_awaited_once_with(db, endpoint.user_id)
    else:
        personal_chat.assert_not_awaited()


async def test_telegram_new_selects_a_separate_chat(monkeypatch) -> None:
    db = AsyncMock(spec=AsyncSession)
    session = ChatSession(id=uuid4())
    endpoint = MessagingEndpoint(id=uuid4(), current_session_id=uuid4())
    inbox = MessagingInbox(id=uuid4(), payload={"chatId": "789"})
    monkeypatch.setattr(channel_sessions.controls, "create_chat", AsyncMock(return_value=session.id))

    await telegram._command(db, inbox, endpoint, "/new")

    assert endpoint.current_session_id == session.id


async def test_telegram_progress_target_copies_state_before_rollback(monkeypatch) -> None:
    run_id = uuid4()
    rolled_back = False
    inbox = SimpleNamespace(
        payload={"chatId": "123", "userId": "456"},
        external_message_id="789",
    )
    endpoint = SimpleNamespace(
        paired_chat_id="123",
        paired_user_id="456",
        enabled=True,
        deleted_at=None,
        provider="telegram",
    )
    user = SimpleNamespace(is_active=True)

    class Run:
        @property
        def status(self):
            if rolled_back:
                raise AssertionError("run was accessed after rollback")
            return "running"

    rows = Mock()
    rows.one_or_none.return_value = (inbox, endpoint, user, Run())
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = rows

    async def rollback():
        nonlocal rolled_back
        rolled_back = True

    db.rollback.side_effect = rollback

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))

    assert await telegram._progress_target(run_id) == (
        "running",
        "token",
        123,
        789,
    )


async def test_telegram_relays_typing_and_native_drafts(monkeypatch) -> None:
    run_id = uuid4()
    calls = []

    async def events():
        await asyncio.sleep(0.01)
        yield {
            "type": "reasoning.updated",
            "reasoning": {"kind": "content", "text": "secret reasoning"},
        }
        yield {
            "type": "reasoning.updated",
            "reasoning": {"kind": "summary", "text": "**Vorgehen prüfen**"},
        }
        yield {
            "type": "reasoning.updated",
            "reasoning": {"kind": "content", "text": "more private reasoning"},
        }
        yield {
            "type": "run.phase",
            "phase": "waiting_model",
            "modelRequest": 1,
        }
        yield {"type": "message.delta", "delta": "Zwischenstand"}
        yield {
            "type": "message.completed",
            "message": {"toolCalls": [{
                "name": "read_file",
                "toolDisplay": {
                    "group": "filesystem", "groupLabel": "Dateisystem", "icon": "folder",
                    "emoji": "📁", "label": "Pfad lesen", "summary": "note_*_[1].md",
                },
            }]},
        }
        yield {
            "type": "run.phase",
            "phase": "processing_tool",
            "tool": "read_file",
            "toolLabel": "Datei lesen",
            "toolDisplay": {
                "group": "filesystem", "groupLabel": "Dateisystem", "icon": "folder",
                "emoji": "📁", "label": "Pfad lesen", "summary": "note_*_[1].md",
            },
        }
        yield {
            "type": "tool.completed",
            "tool": "read_file",
            "toolLabel": "Datei lesen",
            "toolDisplay": {
                "group": "filesystem", "groupLabel": "Dateisystem", "icon": "folder",
                "emoji": "📁", "label": "Pfad lesen", "summary": "note_*_[1].md",
            },
            "output": "secret output",
            "metadata": {"private": "secret metadata"},
        }
        yield {"type": "run.phase", "phase": "preparing_context", "modelRequest": 2}
        yield {"type": "run.phase", "phase": "waiting_model", "modelRequest": 2}
        yield {"type": "message.delta", "delta": "Antwort"}
        yield {"type": "run.phase", "phase": "finalizing"}
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **kwargs):
            calls.append(("typing", kwargs))

        async def send_message_draft(self, **kwargs):
            calls.append(("draft", kwargs))

    monkeypatch.setattr(telegram, "TYPING_REFRESH_SECONDS", 0.005)
    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(
        telegram.run_events,
        "subscribe",
        lambda _run_id: events(),
    )
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(run_id)

    assert calls[0][0] == "typing"
    drafts = [payload["text"] for kind, payload in calls if kind == "draft"]
    assert drafts == [
        "🧠 Nachdenken",
        "🧠 Nachdenken · Vorgehen prüfen",
        "Zwischenstand",
        "📁 Pfad lesen · note_*_[1].md",
        "Antwort",
    ]
    assert "secret" not in "".join(drafts)
    assert all(
        payload["chat_id"] == 123 and payload["draft_id"] == 456
        for kind, payload in calls
        if kind == "draft"
    )
    assert [
        payload["parse_mode"] for kind, payload in calls if kind == "draft"
    ] == [None, None, telegram.ParseMode.HTML, None, telegram.ParseMode.HTML]


async def test_telegram_replaces_snapshot_text_and_resets_on_continuation(monkeypatch) -> None:
    drafts = []

    async def events():
        yield {"type": "message.delta", "delta": "Old suffix"}
        yield {"type": "run.snapshot", "content": "Complete answer", "events": [{"type": "run.phase", "phase": "waiting_model"}]}
        yield {"type": "message.delta", "delta": " next"}
        yield {"type": "message.continued"}
        yield {"type": "message.delta", "delta": "New answer"}
        yield {"type": "run.completed"}

    bot = AsyncMock()
    bot.__aenter__.return_value = bot
    bot.send_message_draft.side_effect = lambda **kwargs: drafts.append(kwargs["text"])

    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(telegram, "_progress_target", AsyncMock(return_value=("running", "token", 123, 456)))
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: bot)

    await telegram._relay_run_progress(uuid4())

    assert drafts == ["Old suffix", "Complete answer", "Complete answer next", telegram.DRAFT_CLEAR_TEXT, "New answer"]


def test_telegram_omits_finalizing_activity() -> None:
    assert telegram._progress_activity(
        {
            "type": "run.phase",
            "phase": "finalizing",
            "activityLabel": "Abschließen",
        }
    ) is None


async def test_telegram_refreshes_unchanged_draft_before_expiry(monkeypatch) -> None:
    drafts = []

    async def events():
        yield {"type": "message.delta", "delta": "Antwort"}
        await asyncio.sleep(0.02)
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            return None

        async def send_message_draft(self, **kwargs):
            drafts.append(kwargs["text"])

    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(telegram, "DRAFT_REFRESH_SECONDS", 0.005)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(
        telegram.run_events,
        "subscribe",
        lambda _run_id: events(),
    )
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert len(drafts) >= 2
    assert set(drafts) == {"Antwort"}


async def test_telegram_keeps_typing_during_native_draft(monkeypatch) -> None:
    calls = []

    async def events():
        yield {"type": "run.started"}
        yield {"type": "run.phase", "phase": "waiting_model", "modelRequest": 1}
        await asyncio.sleep(0.005)
        yield {"type": "message.delta", "delta": "Antwort"}
        await asyncio.sleep(0.005)
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            calls.append(("typing", None))

        async def send_message_draft(self, **kwargs):
            calls.append(("draft", kwargs["text"]))

    monkeypatch.setattr(telegram, "TYPING_REFRESH_SECONDS", 0.005)
    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert sum(kind == "typing" for kind, _text in calls) >= 2
    drafts = [text for kind, text in calls if kind == "draft"]
    assert drafts == ["⚙️ Verarbeite Anfrage", "Antwort"]


async def test_telegram_clears_stale_activity_when_finalizing_without_text(monkeypatch) -> None:
    drafts = []

    async def events():
        yield {"type": "run.started"}
        yield {"type": "run.phase", "phase": "finalizing"}
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            return None

        async def send_message_draft(self, **kwargs):
            drafts.append(kwargs["text"])

    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert drafts == ["⚙️ Verarbeite Anfrage", telegram.DRAFT_CLEAR_TEXT]


async def test_telegram_previews_completed_message_without_streamed_deltas(monkeypatch) -> None:
    drafts = []

    async def events():
        yield {"type": "run.started"}
        yield {
            "type": "message.completed",
            "message": {"content": "**Fertig**", "toolCalls": []},
        }
        yield {"type": "run.phase", "phase": "finalizing"}
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            return None

        async def send_message_draft(self, **kwargs):
            drafts.append((kwargs["text"], kwargs["parse_mode"]))

    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert drafts == [
        ("⚙️ Verarbeite Anfrage", None),
        ("<b>Fertig</b>", telegram.ParseMode.HTML),
    ]


async def test_telegram_resumes_progress_after_approval(monkeypatch) -> None:
    drafts = []
    typing_statuses = []
    status = "waiting_approval"

    async def events():
        nonlocal status
        yield {
            "type": "approval.created",
            "approval": {
                "id": "approval-1",
                "summary": "secret",
                "details": {
                    "tool": "web_search",
                    "toolDisplay": {
                        "group": "web", "groupLabel": "Web", "icon": "language",
                        "emoji": "🌐", "label": "Im Web suchen", "summary": "MatoLoop",
                    },
                },
            },
        }
        yield {"type": "approval.resolved", "approvalId": "approval-1"}
        status = "running"
        yield {"type": "run.timing", "activeDurationRunning": True}
        yield {"type": "run.completed"}

    async def progress_target(_run_id):
        return status, "token", 123, 456

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            typing_statuses.append(status)

        async def send_message_draft(self, **kwargs):
            drafts.append(kwargs["text"])

    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        progress_target,
    )
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert drafts == ["🔐 Freigabe erforderlich", "🌐 Im Web suchen · MatoLoop"]
    assert typing_statuses == ["running"]


async def test_telegram_pauses_forwarded_approval_until_it_is_resolved(monkeypatch) -> None:
    calls = []

    async def events():
        yield {
            "type": "run.phase",
            "phase": "processing_tool",
            "toolDisplay": {
                "emoji": "🤖", "label": "Aufgaben delegieren", "summary": "Recherche",
            },
        }
        yield {
            "type": "approval.created",
            "approval": {"id": "child-approval", "details": {"tool": "web_search"}},
            "subagentSessionId": "child-session",
        }
        await asyncio.sleep(0.012)
        yield {"type": "approval.resolved", "approvalId": "child-approval"}
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            calls.append(("typing", None))

        async def send_message_draft(self, **kwargs):
            calls.append(("draft", kwargs["text"]))

    monkeypatch.setattr(telegram, "TYPING_REFRESH_SECONDS", 0.005)
    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert [text for kind, text in calls if kind == "draft"] == [
        "🤖 Aufgaben delegieren · Recherche",
        "🔐 Freigabe erforderlich",
        "🤖 Aufgaben delegieren · Recherche",
    ]
    assert sum(kind == "typing" for kind, _text in calls) == 2


async def test_telegram_resumes_progress_after_question(monkeypatch) -> None:
    drafts = []
    typing_statuses = []
    status = "waiting_input"

    async def events():
        nonlocal status
        yield {
            "type": "run.phase",
            "phase": "processing_tool",
            "toolDisplay": {
                "group": "web", "groupLabel": "Web", "icon": "language",
                "emoji": "🌐", "label": "Im Web suchen", "summary": "MatoLoop",
            },
        }
        yield {"type": "question.created", "question": {"id": "question-1"}}
        yield {"type": "question.answered", "questionId": "question-1"}
        status = "running"
        yield {"type": "run.timing", "activeDurationRunning": True}
        yield {"type": "run.completed"}

    async def progress_target(_run_id):
        return status, "token", 123, 456

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            typing_statuses.append(status)

        async def send_message_draft(self, **kwargs):
            drafts.append(kwargs["text"])

    monkeypatch.setattr(
        telegram,
        "_progress_target",
        progress_target,
    )
    monkeypatch.setattr(telegram, "DRAFT_UPDATE_SECONDS", 0)
    monkeypatch.setattr(telegram.run_events, "subscribe", lambda _run_id: events())
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert drafts == [
        "🌐 Im Web suchen · MatoLoop",
        telegram.DRAFT_CLEAR_TEXT,
        "🌐 Im Web suchen · MatoLoop",
    ]
    assert typing_statuses == ["running"]


async def test_telegram_stops_progress_before_final_delivery(monkeypatch) -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()
    run_id = uuid4()

    async def relay(_run_id):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(telegram, "_relay_run_progress", relay)
    telegram.TelegramScheduler._progress_tasks = {}

    telegram.TelegramScheduler._start_progress(run_id)
    await started.wait()
    await telegram.TelegramScheduler._stop_progress(run_id)

    assert cancelled.is_set()
    assert run_id not in telegram.TelegramScheduler._progress_tasks


@pytest.mark.parametrize("with_inbox", [True, False])
async def test_telegram_claims_outbox_with_optional_linked_run(
    monkeypatch, with_inbox
) -> None:
    outbox_id = uuid4()
    inbox_id = uuid4() if with_inbox else None
    run_id = uuid4() if with_inbox else None
    item = MessagingOutbox(
        id=outbox_id,
        endpoint_id=uuid4(),
        inbox_id=inbox_id,
        destination="123",
        deduplication_key="claim-test",
        payload={"text": "test"},
        attempts=0,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [item, run_id] if with_inbox else [item]

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))

    assert await telegram.claim_outbox() == (outbox_id, run_id)
    assert item.status == "processing"
    assert item.attempts == 1
    assert item.processing_at is not None
    assert db.scalar.await_count == (2 if with_inbox else 1)
    db.commit.assert_awaited_once()


async def test_telegram_progress_revalidates_target_before_sending(monkeypatch) -> None:
    calls = []

    async def events():
        await asyncio.sleep(1)
        yield {"type": "run.completed"}

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(side_effect=[("running", "token", 123, 456), None]),
    )
    monkeypatch.setattr(
        telegram.run_events,
        "subscribe",
        lambda _run_id: events(),
    )
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram._relay_run_progress(uuid4())

    assert calls == []


async def test_telegram_progress_failure_does_not_escape(monkeypatch) -> None:
    async def events():
        await asyncio.sleep(1)
        yield {"type": "run.completed"}

    class FailingBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_chat_action(self, **_kwargs):
            raise telegram.NetworkError("unavailable")

    monkeypatch.setattr(
        telegram,
        "_progress_target",
        AsyncMock(return_value=("running", "token", 123, 456)),
    )
    monkeypatch.setattr(
        telegram.run_events,
        "subscribe",
        lambda _run_id: events(),
    )
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FailingBot())

    await telegram._relay_run_progress(uuid4())


async def test_telegram_delivery_renders_markdown(monkeypatch) -> None:
    endpoint_id = uuid4()
    endpoint = MessagingEndpoint(
        id=endpoint_id,
        user_id=uuid4(),
        credential_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    item = MessagingOutbox(
        id=uuid4(),
        endpoint_id=endpoint_id,
        destination="789",
        deduplication_key="test",
        payload={"text": "**Antwort**", "contentFormat": "markdown"},
        status="processing",
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [item, endpoint]
    db.scalar.side_effect = [user, endpoint, item, item]
    sent_messages = []

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_message(self, **kwargs):
            assert db.rollback.await_count == 1
            sent_messages.append(kwargs)
            return SimpleNamespace(message_id=1)

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram.deliver_outbox(item.id)

    assert sent_messages == [
        {
            "chat_id": "789",
            "text": "<b>Antwort</b>",
            "parse_mode": telegram.ParseMode.HTML,
            "reply_markup": None,
        }
    ]
    assert item.status == "delivered"
    assert item.external_message_ids == ["1"]


async def test_telegram_delivery_renders_approval_as_native_buttons(monkeypatch) -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        credential_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    approval = ApprovalRequest(
        id=uuid4(),
        request_type="agent_action",
        user_id=endpoint.user_id,
        session_id=uuid4(),
        run_id=uuid4(),
        action_kind="file_write",
        risk_level="medium",
        title="Datei schreiben?",
        summary="Der Agent möchte eine Datei schreiben.",
        capability="filesystem.write",
        resource_type="file",
        resource_scope="/workspace/test.txt",
        payload={"runActionScope": "a" * 64, "sensitiveAccess": False, "resourceDisplay": "/workspace/test.txt"},
        available_decisions=["allow_once", "deny"],
        status="pending",
    )
    payload = build_approval_payload(approval)
    item = MessagingOutbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        destination="789",
        deduplication_key=f"approval:{approval.id}",
        payload=payload.model_dump(mode="json", by_alias=True),
        status="processing",
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [item, endpoint, approval]
    db.scalar.side_effect = [user, endpoint, item, item]
    sent_messages = []

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_message(self, **kwargs):
            assert db.rollback.await_count == 1
            sent_messages.append(kwargs)
            return SimpleNamespace(message_id=42)

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram.deliver_outbox(item.id)

    assert len(sent_messages) == 1
    sent = sent_messages[0]
    assert sent["text"] == payload.text and "/workspace/test.txt" in sent["text"]
    assert "/approval" not in sent["text"]
    buttons = [row[0] for row in sent["reply_markup"].inline_keyboard]
    assert [button.text for button in buttons] == ["Für diesen Lauf erlauben", "Ablehnen"]
    assert [decode_approval_callback(button.callback_data) for button in buttons] == [
        (approval.id, "allow_once"),
        (approval.id, "deny"),
    ]
    assert item.status == "delivered"


async def test_telegram_delivery_renders_question_as_native_buttons(monkeypatch) -> None:
    endpoint = MessagingEndpoint(
        id=uuid4(),
        user_id=uuid4(),
        credential_id=uuid4(),
        provider="telegram",
        name="Privater Bot",
        enabled=True,
        external_identity="123",
        paired_user_id="456",
        paired_chat_id="789",
    )
    request = QuestionRequest(
        id=uuid4(),
        session_id=uuid4(),
        run_id=uuid4(),
        tool_call_id="call-1",
        questions=[
            {
                "id": "format",
                "type": "single_choice",
                "header": "Format",
                "question": "Welches Format?",
                "options": [{"label": "Kurz"}, {"label": "Ausführlich"}],
                "allow_custom": True,
                "default_answers": [],
            }
        ],
        status="pending",
    )
    session = ChatSession(id=request.session_id, user_id=endpoint.user_id, title="Test")
    payload = MessagingQuestionEnvelope.model_validate(
        {
            "kind": "question",
            "version": 1,
            "questionId": request.id,
            "sessionId": request.session_id,
            "runId": request.run_id,
            "questions": request.questions,
        }
    )
    item = MessagingOutbox(
        id=uuid4(),
        endpoint_id=endpoint.id,
        destination="789",
        deduplication_key=f"question:{request.id}",
        payload=payload.model_dump(mode="json", by_alias=True),
        status="processing",
    )
    user = UserAccount(
        id=endpoint.user_id,
        username="user",
        password_hash="hash",
        is_active=True,
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.side_effect = [item, endpoint, request, session]
    db.scalar.side_effect = [user, endpoint, item, item]
    sent_messages = []

    class FakeBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send_message(self, **kwargs):
            sent_messages.append(kwargs)
            return SimpleNamespace(message_id=42)

    monkeypatch.setattr(telegram, "AsyncSessionFactory", lambda: nullcontext(db))
    monkeypatch.setattr(
        telegram, "channel_provider_allowed", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(telegram, "endpoint_token", AsyncMock(return_value="token"))
    monkeypatch.setattr(telegram, "Bot", lambda **_kwargs: FakeBot())

    await telegram.deliver_outbox(item.id)

    assert len(sent_messages) == 1
    sent = sent_messages[0]
    assert sent["text"] == (
        "Frage 1 von 1: Format\n\nWelches Format?\n\nWähle eine Antwort aus."
    )
    buttons = sent["reply_markup"].inline_keyboard
    assert [button.text for row in buttons for button in row] == [
        "Kurz",
        "Ausführlich",
        "Eigene Antwort",
        "Antworten senden",
        "Ablehnen",
    ]
    decoded_question_id, interaction = decode_question_callback(
        buttons[0][0].callback_data
    )
    assert decoded_question_id == request.id
    assert interaction == QuestionInteraction(action="select", optionIndex=0)
    assert item.status == "delivered"
    assert item.external_message_ids == ["42"]

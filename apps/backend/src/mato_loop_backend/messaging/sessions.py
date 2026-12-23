from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.assistant import ensure_personal_chat
from mato_loop_backend.automations import AutomationError
from mato_loop_backend.media.attachments import AttachmentInput
from mato_loop_backend.messaging.endpoints import stop_endpoint_work
from mato_loop_backend.messaging.outbox import enqueue_text
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    MessagingEndpoint,
    MessagingInbox,
    UserAccount,
)
from mato_loop_backend.sessions import controls
from mato_loop_backend.sessions.commands import (
    CHANNEL_COMMANDS,
    FORK_COMMAND,
    GROUP_LABELS,
    UNLINK_COMMAND,
    channel_command_name,
    parse_command,
    split_command,
)
from mato_loop_backend.sessions.commands import (
    channel_menu as registered_channel_menu,
)
from mato_loop_backend.sessions.fork import fork_session
from mato_loop_backend.sessions.service import SessionServiceError, get_owned_session
from mato_loop_backend.sessions.state import (
    archived_session_clause,
    deleted_session_clause,
    require_session_available,
)
from mato_loop_backend.sessions.workflow_commands import WORKFLOW_COMMANDS


class ChannelMessageError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def channel_menu():
    return [
        (heading, [*items, FORK_COMMAND] if heading == GROUP_LABELS["chat"] else items)
        for heading, items in registered_channel_menu()
    ]


def session_help_sections(provider: str) -> list[tuple[str, list[tuple[str, str]]]]:
    return [
        (heading, [
            (f"/{channel_command_name(item, provider)} {getattr(item, 'argument', '')}".rstrip(), item.description)
            for item in items
        ])
        for heading, items in channel_menu()
    ]


async def fork_channel_session(
    db: AsyncSession, inbox: MessagingInbox, endpoint: MessagingEndpoint, *,
    argument: str, has_attachments: bool, destination: str,
) -> None:
    # The adapters hold the paired endpoint and inbox locks through the fork commit.
    def finish(text: str, target: ChatSession | None = None) -> None:
        if target is not None:
            endpoint.current_session_id = inbox.session_id = target.id
        enqueue_text(db, endpoint, destination=destination, key=f"command:{inbox.id}",
                     text=text, inbox_id=inbox.id)
        inbox.status = "completed"
        inbox.processing_at = inbox.next_attempt_at = inbox.error_code = None

    if argument.strip() or has_attachments:
        finish("/fork wird ohne Argumente oder neue Anhänge ausgeführt.")
    elif endpoint.current_session_id is None:
        finish("Wähle zuerst mit /sessions und /use <ID> eine Session aus.")
    elif await db.scalar(select(ChatSession.id).where(
        ChatSession.id == endpoint.current_session_id,
        ChatSession.user_id == endpoint.user_id,
        ChatSession.session_type == "chat",
        ChatSession.parent_session_id.is_(None),
    )) is None:
        finish("Session nicht gefunden. Nutze /sessions für gültige IDs.")
    else:
        try:
            await fork_session(
                db, endpoint.current_session_id, endpoint.user_id,
                before_commit=lambda target: finish(
                    f"Aktuelle Session: {target.title} ({str(target.id)[:8]})", target,
                ),
            )
        except SessionServiceError as exc:
            raise ChannelMessageError(exc.code) from exc
        return
    await db.commit()


async def session_command(
    db: AsyncSession,
    inbox: MessagingInbox,
    endpoint: MessagingEndpoint,
    text: str,
) -> tuple[str, bool] | None:
    command, argument = split_command(text)
    if not any(command == item.name for item in CHANNEL_COMMANDS):
        return None
    provider = "Telegram" if endpoint.provider == "telegram" else "Teams"
    if command == "help":
        response = "\n\n".join(
            "\n".join([heading, *(f"{name} – {description}" for name, description in commands)])
            for heading, commands in session_help_sections(endpoint.provider)
        )
        response += "\n\nWähle für Git zuerst eine Session mit Computer und Workspace über /use <ID>."
    elif command == 'work':
        response = await controls.work_summary(db, endpoint.user_id)
    elif command == 'sessions':
        sessions = await controls.find_sessions(db, endpoint.user_id, since=datetime.now(UTC) - timedelta(days=7))
        response = ('Letzte Sessions:\n' + '\n'.join(f'{str(s.id)[:8]}  {s.title}' for s in sessions)
                    if sessions else 'Keine Session aus den letzten sieben Tagen gefunden.')
    elif command in {'personal', 'new'}:
        try:
            if command == 'new':
                endpoint.current_session_id = await controls.create_chat(db, await db.get(UserAccount, endpoint.user_id))
                response = 'Die nächste Nachricht startet eine neue Session.'
            else:
                target = await ensure_personal_chat(db, endpoint.user_id)
                await require_session_available(db, target)
                endpoint.current_session_id = target.id
                response = 'Assistent geöffnet.'
        except (AutomationError, SessionServiceError) as exc:
            raise ChannelMessageError('session.readOnly') from exc
    elif command in {'use', 'current', 'stop'}:
        query = select(ChatSession).where(
            ChatSession.user_id == endpoint.user_id, ChatSession.session_type == 'chat',
            ChatSession.parent_session_id.is_(None), ~deleted_session_clause(), ~archived_session_clause(),
        )
        if command == 'use':
            prefix = argument.strip().lower()
            if not 4 <= len(prefix) <= 36 or not all(c in '0123456789abcdef-' for c in prefix):
                return 'Nutze /use <ID> mit einer ID aus /sessions.', False
            query = query.where(cast(ChatSession.id, String).startswith(prefix))
        else:
            query = query.where(ChatSession.id == endpoint.current_session_id)
        rows = (await db.scalars(query.limit(2))).all()
        if len(rows) != 1:
            return 'Session nicht gefunden. Nutze /sessions für gültige IDs.', False
        session = rows[0]
        if command == 'stop':
            run_id = await db.scalar(select(AgentRun.id).where(
                AgentRun.session_id == session.id, AgentRun.parent_run_id.is_(None), AgentRun.automation_origin.is_(False),
                AgentRun.status.in_(('queued', 'running', 'waiting_approval', 'waiting_input')),
            ))
            response = 'Antwort wird gestoppt.' if run_id and AgentRuntime.cancel(run_id) else 'Keine laufende Antwort.'
        else:
            endpoint.current_session_id = session.id
            response = f'Aktuelle Session: {session.title} ({str(session.id)[:8]})'
    elif command == UNLINK_COMMAND.name:
        await stop_endpoint_work(db, endpoint.id, exclude_inbox_id=inbox.id)
        endpoint.paired_user_id = None
        endpoint.paired_chat_id = None
        endpoint.paired_display_name = None
        endpoint.current_session_id = None
        if endpoint.provider == "teams":
            endpoint.external_identity = f"pending:{endpoint.id}"
            endpoint.pairing_code_hash = endpoint.pairing_expires_at = None
            endpoint.channel_state = {"unlinkedBy": str(inbox.id)}
        response = f"{provider} wurde von MatoLoop getrennt."
    else:
        return None
    return response, command == UNLINK_COMMAND.name


async def start_message(
    db: AsyncSession,
    endpoint: MessagingEndpoint,
    inbox: MessagingInbox,
    content: str,
    attachments: list[AttachmentInput],
) -> AgentRun:
    if len(content) > 200_000:
        raise ChannelMessageError("validation.tooLong")
    try:
        command = parse_command(content)
        selected = (
            (inbox.session_id or endpoint.current_session_id)
            if command is not None
            else endpoint.current_session_id
        )
        if command is not None and command not in WORKFLOW_COMMANDS and selected is None:
            raise ChannelMessageError("git.sessionRequired")
        session = await get_owned_session(db, selected, endpoint.user_id) if selected else None
        if selected is not None and (
            session is None or session.user_id != endpoint.user_id or session.session_type != "chat"
        ):
            raise ChannelMessageError("session.notFound")
        if selected is None:
            session = await ensure_personal_chat(db, endpoint.user_id)
        if command is not None:
            inbox.session_id = session.id
        return await AgentRuntime.start(
            db,
            session,
            content,
            run_id=inbox.id,
            attachments=attachments,
            source_type="endpoint",
            source_provider=endpoint.provider,
            source_endpoint_id=endpoint.id,
        )
    except (AutomationError, SessionServiceError) as exc:
        raise ChannelMessageError(exc.code) from exc

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.messaging.sessions import session_command
from mato_loop_backend.models import (
    ChatSession,
    MessagingEndpoint,
    MessagingInbox,
)
from mato_loop_backend.sessions import controls


async def test_channel_slash_commands_do_not_turn_conversation_into_menu_choices():
    endpoint = MessagingEndpoint(id=uuid4(), user_id=uuid4(), current_session_id=uuid4(), provider='telegram')
    inbox = MessagingInbox(status='processing')
    db = AsyncMock(spec=AsyncSession)
    target = ChatSession(id=uuid4(), user_id=endpoint.user_id, title='Planung')
    db.scalars.return_value = MagicMock(all=lambda: [target])
    await session_command(db, inbox, endpoint, '/sessions')
    assert await session_command(db, inbox, endpoint, '1') is None
    assert await session_command(db, inbox, endpoint, 'Öffne die Session Planung') is None
    assert endpoint.current_session_id != target.id
    await session_command(db, inbox, endpoint, f'/use {target.id}')
    assert endpoint.current_session_id == target.id


async def test_project_hint_disambiguation_uses_owner_scoped_ids():
    db = AsyncMock(spec=AsyncSession)
    owner = uuid4()
    sessions = [ChatSession(id=uuid4(), title='Planung', user_id=owner) for _ in range(2)]
    db.scalars.return_value = MagicMock(all=lambda: sessions)
    project_id = uuid4()
    assert await controls.find_sessions(db, owner, 'Plan', project_id=project_id) == sessions
    query = db.scalars.await_args.args[0].compile()
    assert all(value in query.params.values() for value in (owner, project_id, 'Plan'))
    assert 'parent_session_id IS NULL' in str(query) and 'LIKE' in str(query)


async def test_personal_returns_to_bound_chat_even_if_previous_target_is_missing(monkeypatch):
    endpoint = MessagingEndpoint(id=uuid4(), user_id=uuid4(), current_session_id=uuid4(), provider="telegram")
    db = AsyncMock(spec=AsyncSession)
    target = ChatSession(id=uuid4(), user_id=endpoint.user_id)
    ensure = AsyncMock(return_value=target)
    monkeypatch.setattr("mato_loop_backend.messaging.sessions.ensure_personal_chat", ensure)
    await session_command(db, MessagingInbox(status="processing"), endpoint, "/personal")
    ensure.assert_awaited_once_with(db, endpoint.user_id)
    assert endpoint.current_session_id == target.id
    db.commit.assert_not_awaited()

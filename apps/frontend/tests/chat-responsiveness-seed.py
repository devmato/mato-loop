"""Seed durable chat history for the opt-in frontend responsiveness acceptance run."""

import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select

from mato_loop_backend.db import AsyncSessionFactory, engine
from mato_loop_backend.models import ChatSession, Message, UserAccount


async def seed(owner_id: UUID) -> None:
    titles = [f"RP{tab:02d}" for tab in range(1, 11)]
    async with AsyncSessionFactory.begin() as db:
        owner = await db.get(UserAccount, owner_id)
        if not owner or not owner.is_active:
            raise SystemExit("The isolated stack must have an active test account with that ID.")
        if await db.scalar(select(ChatSession.id).where(ChatSession.user_id == owner_id, ChatSession.title.in_(titles)).limit(1)):
            raise SystemExit("This account already has responsiveness fixtures. Reuse them or use a fresh isolated account.")

        now = datetime.now(UTC)
        sessions = [
            ChatSession(user_id=owner_id, title=title, memory_mode="disabled", web_search_policy="disabled",
                        title_generation_status="completed", last_read_at=now)
            for title in titles
        ]
        db.add_all(sessions)
        await db.flush()
        fixtures = {}
        for session in sessions:
            fixtures[session.title] = {"id": str(session.id)}
            for index in range(1, 401):
                marker = f"{session.title}-{index:04d}"
                is_user = index % 2 == 1
                content = f"{marker} Document the fixture's queue status."
                if not is_user:
                    content = (
                        f"**{marker}** The request is queued. See the status below.\n\n"
                        "- No pending work in this fixture.\n- Follow-up checks are optional.\n\n"
                        "```json\n{\"status\": \"queued\", \"retries\": 0}\n```"
                    )
                message_id = uuid4()
                db.add(Message(id=message_id, session_id=session.id, role="user" if is_user else "assistant", content=content,
                               created_at=now - timedelta(seconds=401 - index), generation_status="completed"))
                if index == 200:
                    fixtures[session.title]["middle"] = f"/?session={session.id}&message={message_id}"
    print(json.dumps(fixtures, indent=2))


async def main(owner_id: UUID) -> None:
    try:
        await seed(owner_id)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-id", required=True, type=UUID, help="UUID of the test account on a disposable stack")
    asyncio.run(main(parser.parse_args().owner_id))

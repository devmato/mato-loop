from __future__ import annotations

import time
from uuid import UUID

PRESENCE_TTL_SECONDS = 15.0
PUSH_IDLE_SECONDS = 300
_presence: dict[tuple[UUID, UUID | None], tuple[UUID | None, float, float]] = {}


def mark_user_present(
    user_id: UUID, *, client_id: UUID | None = None,
    session_id: UUID | None = None, active: bool = True, push_seconds: int | None = None,
) -> None:
    now = time.monotonic()
    _prune(now)
    key = (user_id, client_id)
    if push_seconds is None:
        push_seconds = int(PRESENCE_TTL_SECONDS) if active else 0
    if not active and not push_seconds:
        _presence.pop(key, None)
        return
    _presence[key] = (session_id if active else None, now + min(PRESENCE_TTL_SECONDS, push_seconds) if active else now,
                      now + push_seconds)


def push_pause_remaining(user_id: UUID) -> float:
    now = time.monotonic()
    _prune(now)
    return max(0.0, max((until - now for (owner, _), (_, _, until) in _presence.items() if owner == user_id), default=0.0))


def user_is_present(user_id: UUID) -> bool:
    return presence_remaining(user_id) > 0


def presence_remaining(user_id: UUID) -> float:
    now = time.monotonic()
    _prune(now)
    return max(0.0, max((until - now for (owner, _), (_, until, _) in _presence.items() if owner == user_id), default=0.0))


def session_is_present(user_id: UUID, session_id: UUID) -> bool:
    now = time.monotonic()
    _prune(now)
    return any(
        owner == user_id and current_session == session_id and visible_until > now
        for (owner, _), (current_session, visible_until, _) in _presence.items()
    )


def _prune(now: float) -> None:
    for key, (_, visible_until, push_until) in list(_presence.items()):
        if max(visible_until, push_until) <= now:
            del _presence[key]

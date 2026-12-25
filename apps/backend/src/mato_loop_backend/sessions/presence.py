from __future__ import annotations

import time
from typing import NamedTuple
from uuid import UUID

PRESENCE_TTL_SECONDS = 15.0
PUSH_IDLE_SECONDS = 300
IOS_TTL_SECONDS = 10


class _Presence(NamedTuple):
    session: UUID | None
    visible_until: float
    push_until: float
    ios: bool


_presence: dict[tuple[UUID, UUID | None], _Presence] = {}


def mark_user_present(
    user_id: UUID, *, client_id: UUID | None = None,
    session_id: UUID | None = None, active: bool = True, push_seconds: int | None = None, ios: bool = False,
) -> bool:
    """Return whether a pending delivery should reconsider this client's pause."""
    now = time.monotonic()
    _prune(now)
    key = (user_id, client_id)
    previous = _presence.get(key)
    if ios:
        # Never rely on the phone completing a request just before suspension.
        push_seconds = IOS_TTL_SECONDS if active else 0
    elif push_seconds is None:
        push_seconds = int(PRESENCE_TTL_SECONDS) if active else 0
    if not push_seconds:
        _presence.pop(key, None)
        return previous is not None
    visible = min(PRESENCE_TTL_SECONDS, push_seconds) if active else 0
    current = _Presence(session_id if active else None, now + visible, now + push_seconds, ios)
    _presence[key] = current
    return (not previous or previous.session != current.session or previous.ios != ios
            or previous.push_until - current.push_until > 1)


def push_pause_remaining(user_id: UUID, ios_session: UUID | None = None) -> float:
    """A desktop in another chat must not mute a run started on iOS."""
    now = time.monotonic()
    _prune(now)
    until = now
    for (owner, _), client in _presence.items():
        if owner != user_id:
            continue
        if not ios_session or client.ios:
            until = max(until, client.push_until)
        elif client.session == ios_session:
            until = max(until, client.visible_until)
    return until - now


def desktop_paused(user_id: UUID) -> bool:
    now = time.monotonic()
    return any(owner == user_id and not client.ios and client.push_until > now
               for (owner, _), client in _presence.items())


def session_is_present(user_id: UUID, session_id: UUID, *, desktop_only: bool = False) -> bool:
    now = time.monotonic()
    _prune(now)
    return any(
        owner == user_id and client.session == session_id and client.visible_until > now
        and not (desktop_only and client.ios)
        for (owner, _), client in _presence.items()
    )


def _prune(now: float) -> None:
    for key, client in list(_presence.items()):
        if client.push_until <= now:
            del _presence[key]

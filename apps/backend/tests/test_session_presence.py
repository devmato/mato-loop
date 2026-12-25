from uuid import uuid4

from mato_loop_backend.sessions import presence


def test_presence_is_user_scoped_renewable_and_expires(monkeypatch) -> None:
    now = 100.0
    monkeypatch.setattr(presence.time, "monotonic", lambda: now)
    monkeypatch.setattr(presence, "_presence", {})
    user_id = uuid4()

    presence.mark_user_present(user_id)

    assert presence.push_pause_remaining(user_id) == presence.PRESENCE_TTL_SECONDS
    assert not presence.push_pause_remaining(uuid4())
    now += presence.PRESENCE_TTL_SECONDS - 1
    presence.mark_user_present(user_id)
    now += 1
    assert presence.push_pause_remaining(user_id) > 0
    now += presence.PRESENCE_TTL_SECONDS - 1
    assert not presence.push_pause_remaining(user_id)


def test_session_presence_tracks_tabs_and_releases_only_the_leaving_tab(monkeypatch) -> None:
    now = 100.0
    monkeypatch.setattr(presence, "_presence", {})
    monkeypatch.setattr(presence.time, "monotonic", lambda: now)
    user_id, session_id, first, second = uuid4(), uuid4(), uuid4(), uuid4()
    presence.mark_user_present(user_id, client_id=first, session_id=session_id)
    presence.mark_user_present(user_id, client_id=second, session_id=session_id)
    presence.mark_user_present(user_id, client_id=first, active=False)
    assert presence.session_is_present(user_id, session_id)
    presence.mark_user_present(user_id, client_id=second, active=False, push_seconds=300)
    assert not presence.session_is_present(user_id, session_id)
    now += 299
    assert presence.push_pause_remaining(user_id) == 1
    assert not presence.push_pause_remaining(uuid4())
    presence.mark_user_present(user_id, client_id=second, active=False)
    assert not presence.push_pause_remaining(user_id)


def test_missing_ios_background_report_expires_without_clearing_desktop(monkeypatch) -> None:
    now = 100.0
    monkeypatch.setattr(presence, "_presence", {})
    monkeypatch.setattr(presence.time, "monotonic", lambda: now)
    owner, chat = uuid4(), uuid4()
    presence.mark_user_present(owner, client_id=uuid4(), session_id=uuid4(), push_seconds=300)
    presence.mark_user_present(owner, client_id=uuid4(), session_id=chat, ios=True, push_seconds=300)
    assert presence.session_is_present(owner, chat) and not presence.session_is_present(owner, chat, desktop_only=True)
    now += 10
    assert presence.push_pause_remaining(owner, chat) == 0 and presence.push_pause_remaining(owner) == 290

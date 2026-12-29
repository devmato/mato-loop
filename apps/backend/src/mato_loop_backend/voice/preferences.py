"""Spoken preferences for the current chat, independent of the conversation model."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import ChatSession, UserAccount
from mato_loop_backend.providers.adaptive_config import model_reasoning_profile
from mato_loop_backend.providers.settings_service import available_model
from mato_loop_backend.sessions import service
from mato_loop_backend.sessions.contracts import SessionUpdateRequest
from mato_loop_backend.settings import apply_session_ai, load_effective_ai
from mato_loop_backend.settings.effective import (
    load_effective_agent_profiles,
    session_agent_allowed,
)
from mato_loop_backend.settings.models import ChatModelOverride, ModelCapability, ReasoningEffort
from mato_loop_backend.settings.session_profiles import SessionProfileSnapshot
from mato_loop_backend.voice import outcome


class Preferences(BaseModel):
    """Use settings to read the current chat preferences. List profiles, models or efforts.
    Use profile, model or reasoning only for an explicit change to the next task, not the voice model.
    The host confirms changes.
    """

    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    action: Literal['settings', 'profiles', 'models', 'efforts', 'profile', 'model', 'reasoning']
    value: str = Field(default='', max_length=200, description='Exact spoken profile or work model name only.')
    number: int | None = Field(default=None, ge=1, le=10, description='For profile or model: position in the last spoken list, instead of value.')
    effort: Literal['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'] = Field(
        default='', description='Only for reasoning: the requested effort level.',
    )


@dataclass(slots=True, frozen=True)
class Pending:
    binding: tuple
    tool: Preferences
    selection: UUID

    async def current(self, db, session: ChatSession) -> bool:
        return self.binding == _binding(session) and await _selection(db, session, self.tool) == self.selection


_FIELDS = {'profile': 'Agentenprofil', 'model': 'Arbeitsmodell', 'reasoning': 'Denkstufe'}
_EFFORTS = {
    'none': 'Aus', 'minimal': 'Minimal', 'low': 'Niedrig', 'medium': 'Mittel',
    'high': 'Hoch', 'xhigh': 'Sehr hoch', 'max': 'Maximum', 'ultra': 'Ultra',
}


def _binding(session: ChatSession) -> tuple:
    return (
        session.id, session.user_id, session.agent_profile_id, session.model_config_id,
        session.reasoning_effort, session.trust_level, (session.session_profile or {}).get('agent_models'),
    )


def _label(name: str) -> bool:
    from . import controller

    return bool(name and len(name) <= 200 and controller.spoken_reply(name) == name)


def _spoken(name: str, text: str) -> bool:
    return _label(name) and bool(re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text, re.I))


async def _options(db, session: ChatSession, action: str) -> list[tuple[str, UUID]]:
    if action == 'profiles':
        profiles = await load_effective_agent_profiles(db, session.user_id)
        return [(p.name, p.id) for p in profiles.profiles
                if p.enabled and session_agent_allowed(session, p.id) and _label(p.name)]
    ai = await load_effective_ai(db, session.user_id)
    if action == 'models':
        return [(m.name or m.model_id, m.id) for m in ai.models
                if m.supports_tools and available_model(ai, m.id, ModelCapability.CHAT) and _label(m.name or m.model_id)]
    ai = apply_session_ai(ai, session)
    model = available_model(ai, ai.default_model_id, ModelCapability.CHAT)
    provider = service.provider_for_session(ai, model)
    profile = model_reasoning_profile(provider, model) if model and model.supports_tools and provider else None
    # Bind an effort to the model that supports it, including when the model is inherited.
    return [(_EFFORTS[level], model.id) for level in profile.options] if profile else []


async def _settings(db, session: ChatSession) -> str:
    ai = apply_session_ai(await load_effective_ai(db, session.user_id), session)
    profiles = await _options(db, session, 'profiles')
    profile = next((name for name, key in profiles if key == session.agent_profile_id), None)
    model = available_model(ai, ai.default_model_id, ModelCapability.CHAT)
    name = (model.name or model.model_id) if model and model.supports_tools else ''
    effort = _EFFORTS.get(ai.reasoning_effort, 'Providerstandard')
    return outcome('settings', model=name if _label(name) else None, profile=profile, effort=effort)


async def _selection(db, session: ChatSession, tool: Preferences) -> UUID | None:
    action = 'efforts' if tool.action == 'reasoning' else tool.action + 's'
    label = tool.value or _EFFORTS[tool.effort]
    matches = [key for name, key in await _options(db, session, action) if name.casefold() == label.casefold()]
    return matches[0] if len(matches) == 1 else None


async def execute(db, live, session, tool: Preferences, text: str) -> str:
    """Called after the coordinator has locked and validated the active chat."""
    if session.id != live.session_id or session.user_id != live.user_id or session.parent_session_id:
        return outcome('settings_unavailable')
    action = tool.action
    options, live.turn.options = live.turn.options, ()
    if tool.number is not None:
        if (tool.value or tool.effort or tool.number > len(options)
                or options[tool.number - 1].tool.action != action):
            return outcome('exact_setting_name_required', field=action)
        pending = options[tool.number - 1]
        tool = pending.tool
        if not await pending.current(db, session):
            return outcome('selection_changed', saved=False)
    elif ((action in {'profile', 'model'}) != bool(tool.value) or (action == 'reasoning') != bool(tool.effort)
          or (tool.value and not _spoken(tool.value, text))):
        return outcome('exact_setting_name_required', field=action)
    elif action == 'settings':
        return await _settings(db, session)
    elif action in {'profiles', 'models', 'efforts'}:
        rows = await _options(db, session, action)
        shown = rows[:10]
        labels = [name for name, _ in shown]
        if not shown or action == 'efforts':
            return outcome('options', category=action, labels=labels, more=len(rows) > 10)
        reply = outcome('options', category=action, labels=labels, total=len(rows), exact=True)
        binding = _binding(session)
        change = 'model' if action == 'models' else 'profile'
        reply.options = tuple(Pending(binding, Preferences(action=change, value=name), key) for name, key in shown)
        return reply
    else:
        selected = await _selection(db, session, tool)
        if selected is None:
            return outcome('setting_not_unique', field=action, check_in_chat=True)
        pending = Pending(_binding(session), tool, selected)
    live.confirmation, live.confirm_until = ('preferences', pending), 0
    label = tool.value or _EFFORTS[tool.effort]
    scope = f'{_FIELDS[action]} im aktuellen Chat ab dem nächsten Auftrag auf „{label}“ setzen'
    if action == 'model':
        scope += ', einschließlich Zurücksetzen einer eigenen Denkstufe für das aktive Profil'
    return outcome('confirm', scope=scope)


async def confirm(db, live, pending: Pending) -> str:
    """Only the host's played, unexpired confirmation can consume this selection."""
    from . import steering

    session = await db.get(ChatSession, live.session_id)
    if (not isinstance(pending, Pending) or not session or session.parent_session_id
            or session.user_id != live.user_id or not await pending.current(db, session)):
        return outcome('selection_changed', saved=False)
    tool = pending.tool
    if tool.action == 'profile':
        patch = SessionUpdateRequest(agent_profile_id=pending.selection)
    else:
        config = SessionProfileSnapshot.model_validate(session.session_profile or {})
        if tool.action == 'model':
            choice = ChatModelOverride(model_id=pending.selection)
        else:
            choice = config.agent_models.get(session.agent_profile_id) or ChatModelOverride()
            choice = choice.model_copy(update={'reasoning_effort': ReasoningEffort(tool.effort)})
        config.agent_models[session.agent_profile_id] = choice
        patch = SessionUpdateRequest(session_profile=config)

    async def saved(db, item):
        return {'id': str(item.id)}

    try:
        await service.update_session(
            session.id, patch, await db.get(UserAccount, live.user_id), db, storage_factory=SessionStorage,
            owned_session_query=service.get_owned_session, session_serializer=saved, voice_connection_id=live.id,
        )
    except service.SessionServiceError as exc:
        return steering.failure(exc.code)
    live.events.append({'type': 'preferences.changed', 'sessionId': str(session.id)})
    return outcome('setting_saved', field=tool.action, value=tool.value or _EFFORTS[tool.effort], effective='next_task')

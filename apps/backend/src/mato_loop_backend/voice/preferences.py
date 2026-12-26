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


class Preferences(BaseModel):
    """Use settings to read the current chat preferences. List profiles, models or efforts.
    Use profile, model or reasoning only for an explicit change to the next task, not the voice model.
    The host confirms changes.
    """

    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    action: Literal['settings', 'profiles', 'models', 'efforts', 'profile', 'model', 'reasoning']
    value: str = Field(default='', max_length=200, description='Exact spoken profile or work model name only.')
    effort: Literal['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'] = Field(
        default='', description='Only for reasoning: the requested effort level.',
    )


@dataclass(slots=True, frozen=True)
class Pending:
    binding: tuple
    tool: Preferences
    selection: UUID


_CHANGED = 'Die Auswahl hat sich geändert. Ich habe nichts gespeichert.'
_FIELDS = {'profile': 'das Agentenprofil', 'model': 'das Arbeitsmodell', 'reasoning': 'die Denkstufe'}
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
    profile = next((name for name, key in profiles if key == session.agent_profile_id), 'nicht abrufbar')
    model = available_model(ai, ai.default_model_id, ModelCapability.CHAT)
    name = (model.name or model.model_id) if model and model.supports_tools else ''
    name = name if _label(name) else 'nicht abrufbar'
    effort = _EFFORTS.get(ai.reasoning_effort, 'Providerstandard')
    return f'Ich sehe für diesen Chat: Agentenprofil: {profile}. Arbeitsmodell: {name}. Denkstufe: {effort}.'


async def _selection(db, session: ChatSession, tool: Preferences) -> UUID | None:
    action = 'efforts' if tool.action == 'reasoning' else tool.action + 's'
    label = tool.value or _EFFORTS[tool.effort]
    matches = [key for name, key in await _options(db, session, action) if name.casefold() == label.casefold()]
    return matches[0] if len(matches) == 1 else None


async def execute(db, live, session, tool: Preferences, text: str) -> str:
    """Called after the coordinator has locked and validated the active chat."""
    from .navigation import Reply

    if session.id != live.session_id or session.user_id != live.user_id or session.parent_session_id:
        return 'Ich kann diese Einstellungen hier nicht aufrufen.'
    action = tool.action
    if ((action in {'profile', 'model'}) != bool(tool.value) or (action == 'reasoning') != bool(tool.effort)
            or (tool.value and not _spoken(tool.value, text))):
        return 'Ich brauche die genaue Bezeichnung. Bitte nenne sie noch einmal.'
    if action == 'settings':
        return Reply(await _settings(db, session), origin='notification')
    if action in {'profiles', 'models', 'efforts'}:
        names = [name for name, _ in await _options(db, session, action)]
        if not names:
            return 'Ich finde dafür keine verfügbaren Optionen.'
        listing = ', '.join(names[:10]) + ('. Es gibt noch weitere.' if len(names) > 10 else '.')
        return Reply(f'Ich kann Folgendes auswählen: {listing}', origin='notification')
    selected = await _selection(db, session, tool)
    if selected is None:
        return 'Ich kann diese Auswahl nicht eindeutig zuordnen. Bitte prüfe sie im Chat.'
    live.confirmation, live.confirm_until = ('preferences', Pending(_binding(session), tool, selected)), 0
    label = tool.value or _EFFORTS[tool.effort]
    return f'Soll ich für den nächsten Auftrag {_FIELDS[action]} auf „{label}“ setzen?'


async def confirm(db, live, pending: Pending) -> str:
    """Only the host's played, unexpired confirmation can consume this selection."""
    from . import steering

    session = await db.get(ChatSession, live.session_id)
    if (not isinstance(pending, Pending) or not session or session.parent_session_id
            or session.user_id != live.user_id or pending.binding != _binding(session)):
        return _CHANGED
    tool = pending.tool
    if await _selection(db, session, tool) != pending.selection:
        return _CHANGED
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
    return 'Ich habe die Einstellung für den nächsten Auftrag gespeichert.'

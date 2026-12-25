"""Bounded, owner-scoped orientation for a conversation, never an agent checkpoint."""
from __future__ import annotations

import re
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import AgentRun, ChatSession, Message, Project
from mato_loop_backend.settings.effective import (
    apply_session_ai,
    load_agent_profile,
    load_effective_agent_identity,
    load_effective_agent_profiles,
    load_effective_ai,
    session_agent_allowed,
)
from mato_loop_backend.voice import controller


def clean(text: str, limit: int) -> str:
    if not text or controller.protected(text):
        return ''
    return ' '.join(re.sub(r'```.*?(?:```|$)|~~~.*?(?:~~~|$)|https?://\S+', '', text, flags=re.S).split())[:limit]


def summary(session: ChatSession) -> dict:
    value = session.session_summary or {}
    if value.get('sourceRevision') != session.summary_source_revision or not value.get('coveredThroughMessageId'):
        return {}
    return value


async def orientation(db: AsyncSession, session: ChatSession, run: AgentRun | None, *, connected_at, references=()) -> dict:
    data = {'session': clean(session.title, 160), 'status': run.status if run else 'idle'}
    if references and references[0].kind == 'listed':
        data['listed'] = [ref.title for ref in references]
    elif references:
        data['notices'] = sum(r.id is not None for r in references)
        if len(references) == 1:
            ref, = references
            data['reference'] = {'title': ref.title, 'kind': ref.kind}
    agent = await load_agent_profile(db, session.user_id, session.agent_profile_id)
    ai = apply_session_ai(await load_effective_ai(db, session.user_id), session)
    model = next((item for item in ai.models if item.id == ai.default_model_id), None)
    data['nextRun'] = {'agent': clean(agent.name, 80), 'reasoning': ai.reasoning_effort,
                       'model': clean(model.name or model.model_id, 100) if model else None}
    data['assistant'] = clean((await load_effective_agent_identity(db, session.user_id, agent)).display_name, 80)
    if session.project_id:
        data['project'] = clean(await db.scalar(select(Project.name).where(
            Project.id == session.project_id, Project.user_id == session.user_id,
        )), 120)
    stored = summary(session)
    # Only ordinary user messages and actual final answers, never tools or host commentary.
    query = select(Message.role, func.left(Message.content, 4000)).where(
        Message.session_id == session.id, Message.created_at < connected_at,
        Message.content != '', Message.generation_status == 'completed',
        Message.error_code.is_(None), Message.provider_data['_matoloop']['source']['noteOnly'].as_boolean().is_not(True),
        (Message.role == 'user') | ((Message.role == 'assistant') & select(AgentRun.id).where(
            AgentRun.session_id == session.id, AgentRun.result_message_id == Message.id,
        ).exists()),
    )
    if stored:
        anchor = await db.scalar(select(Message.created_at).where(
            Message.id == UUID(stored['coveredThroughMessageId']), Message.session_id == session.id,
        ))
        if anchor and anchor < connected_at:
            data['overview'] = clean(stored.get('overview'), 240)
            data['items'] = [{'status': item['status'], 'text': clean(item['text'], 220)}
                             for item in stored.get('items', [])[:6]]
            query = query.where(tuple_(Message.created_at, Message.id) > (anchor, UUID(stored['coveredThroughMessageId'])))
    rows = (await db.execute(query.order_by(Message.created_at.desc(), Message.id.desc()).limit(5))).all()
    data['recent'] = [{'role': role, 'text': excerpt} for role, text in reversed(rows)
                      if (excerpt := clean(text, 350))]
    return data


async def request_excerpt(db: AsyncSession, session: ChatSession, run_id: UUID) -> str:
    return clean(await db.scalar(select(func.left(Message.content, 4000)).join(AgentRun, AgentRun.input_message_id == Message.id).where(
        AgentRun.id == run_id, AgentRun.session_id == session.id, Message.session_id == session.id, Message.role == 'user',
        Message.provider_data['_matoloop']['source']['noteOnly'].as_boolean().is_not(True),
    )), 200)


async def project_names(db, user_id, limit):
    return (await db.scalars(select(Project.name).where(
        Project.user_id == user_id, Project.archived_at.is_(None), Project.delete_at.is_(None),
    ).order_by(Project.updated_at.desc(), Project.id.desc()).limit(limit))).all()


async def vocabulary(db, session, profile, ai) -> str:
    identity = await load_effective_agent_identity(db, session.user_id)
    profiles = await load_effective_agent_profiles(db, session.user_id, include_integrations=False)
    names = [p.name for p in profiles.profiles if p.enabled and session_agent_allowed(session, p.id)]
    words = [identity.display_name, *names[:5]]
    # An explicitly selected voice stack is a helper for this purpose, not a change to chat visibility.
    for fact in (profile.preferred_name, profile.full_name, profile.primary_residence):
        value = fact.private_only or fact.both or fact.public_only
        if value and len(value) <= 64 and all(c.isalpha() or c in " .,'’-" for c in value):
            words.append(value)
    if session.project_id:
        words.append(await db.scalar(select(Project.name).where(Project.id == session.project_id, Project.user_id == session.user_id)))
    words.extend(await project_names(db, session.user_id, 5))
    words.extend([session.title, *(model.name or model.model_id for model in ai.models if model.enabled)][:6])
    words.append(summary(session).get('overview'))
    tokens = dict.fromkeys(term for index, word in enumerate(words) if word for term in re.findall(
        r'\b[A-ZÄÖÜ][\w.-]{1,39}\b', clean(word, 240), flags=0 if index else re.I,
    ))
    return ', '.join(list(tokens)[:20])[:300]

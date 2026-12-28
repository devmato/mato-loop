"""Bounded, owner-scoped orientation for a conversation, never an agent checkpoint."""
from __future__ import annotations

import re
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.activity import run_activity_label
from mato_loop_backend.agent.todos import todo_snapshot
from mato_loop_backend.events import run_events
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project
from mato_loop_backend.notifications import SessionNotice
from mato_loop_backend.sessions.controls import session_query
from mato_loop_backend.sessions.service import ACTIVE_RUN_STATUSES
from mato_loop_backend.sessions.state import archived_session_clause, deleted_session_clause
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


async def recent_sessions(db, live, project_id=None):
    query = session_query(live.user_id, project_id=project_id, exclude=live.session_id)
    status = select(AgentRun.status).where(
        AgentRun.session_id == ChatSession.id, AgentRun.parent_run_id.is_(None),
    ).order_by(AgentRun.status.in_(ACTIVE_RUN_STATUSES).desc(), AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1)
    rows = await db.execute(query.add_columns(status.scalar_subquery()).limit(10))
    return {SessionNotice(None, 'listed', label, key, None): dict(
        title=label, project=clean(project, 80), status=state or 'idle', lastActivity=at.isoformat(timespec='seconds'),
    ) for key, title, project, at, state in rows if (label := clean(title, 80))}


async def orientation(db: AsyncSession, session: ChatSession, run: AgentRun | None, live) -> dict:
    data = {'session': clean(session.title, 160), 'status': run.status if run else 'idle'}
    references, connected_at = live.references, live.connected_at
    discussed = live.discussed
    if references and references[0].kind == 'listed':
        query = session_query(session.user_id).with_only_columns(ChatSession.id, ChatSession.title).order_by(None)
        rows = await db.execute(query.where(ChatSession.id.in_([r.session_id for r in references])))
        if {key: clean(title, 80) for key, title in rows} == {r.session_id: r.title for r in references}:
            data['chatList'] = [ref.title for ref in references]
        else:
            live.references = ()
    elif references:
        data['notices'] = sum(r.id is not None for r in references)
        if len(references) > 1:
            data['updates'] = [{'title': r.title, 'kind': r.kind} for r in references]
        if len(references) == 1:
            ref, = references
            facts, _, _ = await work(db, live, ref.session_id)
            # A notice alone authorizes its preview, not unrelated work details.
            data['reference'] = {'title': ref.title, 'kind': ref.kind, 'status': facts['status']}
            if discussed and discussed.session_id == ref.session_id:
                data['reference'].update(facts)
                discussed = None
    if discussed:
        facts, _, _ = await work(db, live, discussed.session_id)
        data['discussed'] = {'title': discussed.title, **facts}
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


async def work(db, live, session_id, *, record=None):
    """One owner-scoped view for the open chat, a spoken reference and event delivery.

    Return result identities separately. Only an explicit reading may fetch the
    contents of a previous answer. Do not mark a silent context refresh as heard.
    """
    query = select(AgentRun.id, AgentRun.status, AgentRun.result_message_id, AgentRun.automation_origin,
                   func.left(Message.content, 4000).label('request')).join(
        ChatSession, ChatSession.id == AgentRun.session_id,
    ).outerjoin(Message, (Message.id == AgentRun.input_message_id) & (Message.session_id == session_id)
                & (Message.role == 'user') & Message.provider_data['_matoloop']['source']['noteOnly'].as_boolean().is_not(True)).where(
        ChatSession.id == session_id, ChatSession.user_id == live.user_id, ChatSession.parent_session_id.is_(None),
        ChatSession.session_type == 'chat', ~archived_session_clause(), ~deleted_session_clause(), AgentRun.parent_run_id.is_(None),
    ).order_by(AgentRun.status.in_(ACTIVE_RUN_STATUSES).desc(), AgentRun.created_at.desc(), AgentRun.id.desc())
    current = (await db.execute(query.limit(1))).first()
    if not current:
        return {'status': 'idle'}, None, None
    turn = live.run_turns.get(current.id)
    facts = {'status': current.status, 'request': turn.request if turn else clean(current.request, 200)}
    active = current.status in ACTIVE_RUN_STATUSES
    if current.automation_origin:
        facts['automation'] = True
    if current.status == 'running' and not current.automation_origin:
        runtime = Message.provider_data['_matoloop']
        message = await db.scalar(select(Message).where(
            Message.session_id == session_id, Message.role == 'tool', Message.error_code.is_(None),
            runtime['toolName'].as_string() == 'todo_write', runtime['runId'].as_string() == str(current.id),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
        todos = (todo_snapshot(message) or []) if message else []
        step = next((item['content'] for item in todos if item['status'] == 'in_progress'), '')
        facts['completedSteps'] = sum(item['status'] == 'completed' for item in todos)
        if step:
            facts['step'] = clean(step, 160)
        elif tool := run_events.active_tool(current.id):
            facts['activity'] = run_activity_label('processing_tool', tool=tool)
    if current.status in {'waiting_approval', 'waiting_input'}:
        facts['pending'] = 'approval' if current.status == 'waiting_approval' else 'question'
    result = None if active else current.result_message_id
    previous = (await db.execute(query.where(AgentRun.id != current.id, AgentRun.result_message_id.is_not(None),
                                            AgentRun.status.not_in(ACTIVE_RUN_STATUSES)).limit(1))).first()
    if result or previous:
        last = current if result else previous
        facts['lastAnswer'] = {'request': clean(last.request, 200), 'status': last.status, 'current': bool(result)}
    snapshot = {'task': current.id, 'status': current.status, 'step': facts.get('step'),
                'completedSteps': facts.get('completedSteps', 0), 'answer': result}
    if before := live.observed.get(session_id):
        facts['changedSinceQuery'] = [key for key, value in snapshot.items() if value != before[key]]
    if record is not None:
        record[session_id] = snapshot
    return facts, result, previous.result_message_id if previous else None


async def project_names(db, user_id, limit):
    return (await db.scalars(select(Project.name).where(
        Project.user_id == user_id, Project.archived_at.is_(None), Project.delete_at.is_(None),
    ).order_by(Project.updated_at.desc(), Project.id.desc()).limit(limit))).all()


async def vocabulary(db, session, profile, ai) -> str:
    identity = await load_effective_agent_identity(db, session.user_id)
    profiles = await load_effective_agent_profiles(db, session.user_id, include_integrations=False)
    names = [p.name for p in profiles.profiles if p.enabled and session_agent_allowed(session, p.id)]
    words = [identity.display_name]
    # An explicitly selected voice stack is a helper for this purpose, not a change to chat visibility.
    for fact in (profile.preferred_name, profile.full_name, profile.primary_residence):
        value = fact.private_only or fact.both or fact.public_only
        if value and len(value) <= 64 and all(c.isalpha() or c in " .,'’-" for c in value):
            words.append(value)
    if session.project_id:
        words.append(await db.scalar(select(Project.name).where(Project.id == session.project_id, Project.user_id == session.user_id)))
    words.extend(await project_names(db, session.user_id, 10))
    words.extend(names[:5])
    words.extend([session.title, *(model.name or model.model_id for model in ai.models if model.enabled)][:6])
    words.append(summary(session).get('overview'))
    tokens = dict.fromkeys(term for index, word in enumerate(words) if word for term in re.findall(
        r'\b[A-ZÄÖÜ][\w.-]{1,39}\b', clean(word, 240), flags=0 if index else re.I,
    ))
    return ', '.join(list(tokens)[:20])[:300]

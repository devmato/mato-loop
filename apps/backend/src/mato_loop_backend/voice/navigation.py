"""Connection-local navigation and quiet-boundary notices. No agent runs for UI choices."""
from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from datetime import UTC, datetime
from difflib import get_close_matches
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    Message,
    Notification,
    UserAccount,
    VoiceConnection,
)
from mato_loop_backend.notifications import NotificationService, SessionNotice
from mato_loop_backend.search import GlobalSearchService
from mato_loop_backend.sessions import controls, service
from mato_loop_backend.sessions.contracts import SendMessageRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.tools.arguments import QuestionArguments
from mato_loop_backend.voice import context, controller, delegation, questions, steering


def focus(live, enabled: bool) -> str:
    live.focus = enabled
    live.notice_since = datetime.now(UTC)
    live.notices_pending = False
    live.events.append({'type': 'focus', 'enabled': enabled})
    return 'Fokusmodus aktiviert.' if enabled else 'Fokusmodus deaktiviert.'


def changed(live, target: ChatSession) -> None:
    live.events.append({'type': 'session.changed', 'sessionId': str(target.id), 'title': target.title,
                        'projectId': str(target.project_id) if target.project_id else None})


async def switch(coordinator, db: AsyncSession, live, session_id: UUID) -> None:
    from mato_loop_backend.voice.service import owned_chat, resolve

    if (live.carplay and not live.carplay_navigation) or live.phase in {'starting', 'ended', 'closing'}:
        raise SessionServiceError(409, 'voice.notActive')
    if session_id == live.session_id:
        changed(live, await owned_chat(db, session_id, live.user_id))
        return
    target = await coordinator.prepare_chat(db, session_id, live.user_id)
    _, _, _, binding, _ = await resolve(db, target, live.model_id)
    if binding != live.binding:
        raise SessionServiceError(409, 'voice.bindingChanged')
    await asyncio.to_thread(SessionStorage().provision, target.id, target.project_id, user_id=live.user_id)
    record = await db.get(VoiceConnection, live.id, populate_existing=True, with_for_update=True)
    if (not record or record.user_id != live.user_id or record.session_id != live.session_id
            or record.status != 'active' or record.lease_until <= datetime.now(UTC) or live.phase in {'ending', 'ended', 'closing'}):
        raise SessionServiceError(409, 'voice.notActive')
    previous = await db.get(ChatSession, live.session_id)
    record.session_id = target.id
    await db.commit()
    live.discard_ack('switch')
    live.references = (SessionNotice(None, 'previous', context.clean(previous.title, 80), live.session_id, None),)
    live.session_id = session_id
    # Keep short conversational exchanges, not task results or in-flight work from the previous chat.
    live.history = type(live.history)(((u, a) for u, a in live.history if u and a), maxlen=live.history.maxlen)
    live.last_spoken = '', ()
    live.pending_read = None
    live.turns.clear()
    live.user_speaking = False
    live.confirm_until = 0
    live.pending_reply = live.question = live.confirmation = None
    live.active_voice_approval = live.repeat_approval = None
    live.notified_approvals.clear()
    live.notified_questions.clear()
    live.remaining_audio.clear()
    if live.internal:
        live.internal.reset_input()
    if live.playback:
        await coordinator.interrupt(live)
    changed(live, target)
    live.result_check_pending = True
    live.result_wakeup.set()


async def notices(db, live, *, requested: bool = False) -> str:
    if live.carplay or (not requested and (not live.notices_pending or live.focus)):
        return ''
    live.notices_pending = False
    now = datetime.now(UTC)
    rows = await NotificationService.session_notices(
        db, live.user_id, live.session_id, limit=11, since=None if requested else live.notice_since, through=now,
    )
    if requested:
        await live.trace_lookup_result('notifications', count=min(len(rows), 10), more=len(rows) > 10)
    if live.focus and not requested:
        return ''
    if not rows:
        if requested:
            return await lookup_reply(db, live, 'Keine ungelesenen Rückmeldungen aus anderen Sessions.')
        return ''
    # Read-once notifications can disappear before the next utterance. Keep only exact references.
    live.references = tuple(replace(r, title=context.clean(r.title, 80)) for r in rows[:10])
    live.notice_since = now
    if len(rows) > 1:
        count = 'mehr als zehn' if len(rows) > 10 else str(len(rows))
        reply = f'Es gibt {count} ungelesene Rückmeldungen aus anderen Sessions.'
        if requested:
            reply += ' Zuletzt: ' + ', '.join(context.clean(r.title, 60) or 'andere Session' for r in rows[:5]) + '.'
        return reply
    row = rows[0]
    label = context.clean(row.title, 80) or 'einer anderen Session'
    if row.message_id or row.kind == 'agent.notice':
        spoken = await notice_content(db, live, row, preview=True)
        if spoken:
            return f'In {label}: {spoken}'
    what = {'approval.requested': 'steht eine Freigabe aus', 'question.requested': 'ist eine Rückfrage offen',
            'session.response': 'liegt ein Ergebnis vor'}.get(row.kind, 'gibt es einen Hinweis')
    return f'In {label} {what}.'


async def notice_content(db, live, ref, *, preview=False):
    if ref.message_id:
        message = await db.scalar(select(Message).where(
            Message.id == ref.message_id, Message.session_id == ref.session_id, Message.role == 'assistant',
        ))
        if message and message.error_code:
            return 'Ein Auftrag ist fehlgeschlagen.'
        source = message.content if message and message.generation_status == 'completed' else None
    else:
        source = await db.scalar(select(Notification.body).where(
            Notification.id == ref.id, Notification.user_id == live.user_id, Notification.session_id == ref.session_id,
            Notification.kind.in_(('agent.notice', 'automation.webhook')),
        ))
    if not source or len(source) > 128_000:
        return ''
    spoken = await asyncio.to_thread(controller.plain_answer, source, narration=True)
    if not preview:
        if spoken != controller._UNSPEAKABLE:
            live.pending_read = ref.message_id
        return spoken
    if spoken == controller._UNSPEAKABLE:
        return ''
    if len(spoken) <= 240:
        return spoken
    # Quote complete sentences only. A qualification or outcome often comes last.
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-ZÄÖÜ0-9])', spoken)
    first, last = sentences[0], sentences[-1]
    if len(first) + len(last) <= 220:
        return f'{first} Am Ende steht: {last}'
    return last if len(last) <= 240 else first if len(first) <= 240 else ''


def allowed_in_car(tool, live, run):
    if isinstance(tool, controller.Notifications):
        return tool.action in {'focus_on', 'focus_off'}
    if isinstance(tool, controller.Sessions):
        return tool.view == 'current' or (live.carplay_navigation and tool.view in {'sessions', 'recent'})
    if isinstance(tool, controller.Switch):
        return live.carplay_navigation
    if isinstance(tool, controller.Respond):
        return tool.action == 'repeat' or (tool.action == 'reply' and not run)
    return isinstance(tool, controller.Send) and not run and tool.target == 'current' and not (tool.title or tool.project)


async def confirm_stop(db, live, target, run):
    if not run:
        return 'Eine Automation kann ich nicht stoppen.' if await delegation.automation_active(db, target.id) else steering.progress(None)
    if not target.title or context.clean(target.title, 160) != target.title or controller.plain_answer(target.title) != target.title:
        return 'Bitte stoppe den Auftrag direkt im Chat.'
    live.confirmation, live.confirm_until = ('stop', str(run.id)), 0
    return f'Soll ich den laufenden Auftrag in „{target.title}“ abbrechen?'


async def stop(db, live, stop_id):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.voice.service import owned_chat

    run = await db.get(AgentRun, UUID(stop_id))
    if run and not run.automation_origin and not run.parent_run_id:
        try:
            target = await owned_chat(db, run.session_id, live.user_id, lock=True)
            if not target.parent_session_id and await delegation.current_run(db, target.id) is run:
                await db.commit()
                if await AgentRuntime.cancel_and_wait(run.id):
                    return 'Der Auftrag wurde gestoppt.'
        except SessionServiceError:
            pass
    return 'Der Auftrag hat sich geändert. Ich habe nichts gestoppt.'


async def send(db, live, target, text, operation_id, run):
    if text.startswith('/') or controller.protected(text):
        return 'Bitte sende das direkt im Chat.'
    receipt = await service.send_message(
        target.id, SendMessageRequest(content=text, run_id=operation_id, enqueue=run is not None),
        await db.get(UserAccount, live.user_id), db, attachments=None, owned_session_query=service.get_owned_session, voice=True,
        duplicate_submission=controls.duplicate_submission, message_serializer=message_payload,
    )
    label = context.clean(target.title, 80) or 'der anderen Session'
    live.references = (SessionNotice(None, 'sent', label, target.id, None),)
    return f'In „{label}“ eingereiht.' if receipt.get('queued') else f'In „{label}“ gestartet.'


async def read(db, live, target, ref, tool, run):
    if tool.view == 'status':
        if run:
            status = steering.progress(run)
        elif await delegation.automation_active(db, target.id):
            status = 'Eine Automation ist aktiv. Wir können weiterreden.'
        else:
            rows = await controls.work_rows(db, live.user_id, ChatSession.id == target.id, limit=1)
            status = controls.RUN_LABELS[rows[0].status] + '.' if rows else steering.progress(None)
        return f'In „{ref.title}“: {status}' if target.id != live.session_id else status
    if not ref.message_id and not ref.id:
        latest = await db.scalar(select(AgentRun.result_message_id).where(
            AgentRun.session_id == target.id, AgentRun.parent_run_id.is_(None), AgentRun.result_message_id.is_not(None),
        ).order_by(AgentRun.completed_at.desc(), AgentRun.id.desc()).limit(1))
        ref = replace(ref, message_id=latest)
        if not latest:
            return await lookup_reply(db, live, 'Es liegt noch kein Ergebnis vor.')
    return await notice_content(db, live, ref) or 'Bitte prüfe die Rückmeldung in der zugehörigen Session.'


def menu_prompt(live, refs, tool, text, *, project_question=''):
    if live.question:
        return 'Bitte nenne beim Abbrechen den genauen Sessiontitel. Deine Auswahl bleibt offen.'
    if project_question:
        prompt = project_question
        labels = list(refs)
    else:
        prompt = 'Welche Rückmeldung soll ich vorlesen?' if isinstance(tool, controller.Read) and tool.view == 'result' else 'Welche Session meinst du?'
        labels = [ref.title or 'Ohne Titel' for ref in refs]
    if len(labels) == 1:
        labels.append('Abbrechen')
    if len(set(map(questions.phrase, labels))) != len(labels):
        labels = [f'{label}, Treffer {i}' for i, label in enumerate(labels, 1)]
    question = QuestionArguments.model_validate({'questions': [{
        'id': 'navigation', 'header': 'Auswahl', 'question': prompt,
        'type': 'single_choice', 'allow_custom': False, 'options': [{'label': label} for label in labels],
    }]})
    spoken = controller.plain_answer(prompt) if project_question and len(refs) == 1 else questions.render_item(question.questions[0])
    if spoken != controller._UNSPEAKABLE:
        live.question = questions.Menu(question, refs, tool, text)
    return spoken


def selection(live, turn):
    menu = live.question
    q = menu.question.questions[0]
    if turn == 'cancel' or isinstance(turn, questions.Turn) and turn.action == 'cancel':
        live.question = None
        return 'Abgebrochen.'
    if (not isinstance(turn, questions.Turn) or turn.action != 'answer' or turn.question != 1 or turn.custom
            or len(turn.options) != 1 or not 1 <= turn.options[0] <= len(q.options)):
        return questions.render_item(q)
    live.question = None
    if turn.options[0] > len(menu.choices):
        return 'Abgebrochen.'
    choice = menu.choices[turn.options[0] - 1]
    if isinstance(choice, str):
        return menu.tool.model_copy(update={'project': choice}), choice, None
    return menu.tool, menu.text, choice


async def lookup_reply(db, live, facts, text='', *, name=''):
    # Only read-only lookup facts, never action confirmations or a new tool call.
    previous = live.history[-1][1] if live.history and not live.history[-1][0] else ''
    reply = await steering.dialogue(
        db, live, 'Rephrase the verified answer for a phone call in German using informal du. Keep the meaning, '
        'names and counts. Use one or two short sentences. Do not repeat previous wording or add questions or details.',
        question=text, earlier_wording=previous if len(previous) <= 240 else '', verified_answer=facts,
    )
    answer = controller.spoken_reply(reply)
    if not answer or name not in answer or facts.endswith('?') and '?' not in answer:
        answer = facts
    await live.trace_lookup_result('answer', facts=facts, answer=answer)
    live.history.append(('', answer))
    return answer


def similar_names(query, names):
    candidates = {name.casefold(): name for name in names if name and context.clean(name, 240) == name}
    return [candidates[key] for key in get_close_matches(query.casefold(), candidates, n=3, cutoff=.75)]


async def project_reply(db, live, name, text):
    matches = await GlobalSearchService.projects(db, owner_id=live.user_id, query=name, active_only=True)
    rows = [p for p in matches if context.clean(p.name, 240) == p.name]
    exact = [p for p in rows if p.name.casefold() == name.casefold()]
    if len(exact) == 1:
        project, = exact
        count = project.session_count
        chats = 'noch keine Chats' if not count else 'einen Chat' if count == 1 else f'{count} Chats'
        facts = f'Das Projekt „{project.name}“ gibt es. Es hat {chats}.'
    elif exact:
        facts = f'Es gibt mehrere Projekte mit dem Namen „{name}“.'
    elif not name and rows:
        facts = 'Zuletzt aktualisierte Projekte: ' + ', '.join(p.name for p in rows) + '.'
    else:
        suggestions = [p.name for p in rows[:3]]
        if name and not suggestions:
            suggestions = similar_names(name, await context.project_names(db, live.user_id, 100))
        suggestions = tuple(dict.fromkeys(s for s in suggestions if len(s) <= 180))
        facts = 'Kein passendes Projekt gefunden.'
        if suggestions:
            await live.trace_lookup_result('projects', suggestions=list(suggestions))
            prompt = 'Welches Projekt meinst du?'
            if len(suggestions) == 1:
                candidate, = suggestions
                prompt = await lookup_reply(db, live, f'Meinst du vielleicht {candidate}?', text, name=candidate)
            return menu_prompt(live, suggestions, controller.Sessions(view='projects'), text, project_question=prompt)
    if live.turn.trace_lookup:
        await live.trace_lookup_result('projects', matches=[{'name': p.name, 'chats': p.session_count} for p in (exact or rows)])
    return await lookup_reply(db, live, facts, text, name=exact[0].name if exact else '')


async def destination(db, live, tool, text):
    listing = isinstance(tool, controller.Sessions)
    if listing:
        if tool.view == 'projects':
            live.references = ()
            return await project_reply(db, live, tool.project, text)
        if tool.view == 'current':
            chat = await db.get(ChatSession, live.session_id)
            return f'Aktuelle Session: {context.clean(chat.title, 80)}.'
        if tool.view == 'work':
            return controller.plain_answer(await controls.work_summary(db, live.user_id))
    elif isinstance(tool, controller.Switch) and tool.number is not None:
        if tool.title or tool.project or tool.number > len(live.references) or live.references[0].kind != 'listed':
            return 'Bitte nenne die Session noch einmal beim Namen.'
        return live.references[tool.number - 1]
    title = '' if listing else tool.title
    choose = isinstance(tool, controller.Switch) and tool.target == 'current'
    if listing or title or tool.project or choose:
        recent = listing and tool.view == 'recent'
        items = await controls.find_sessions(db, live.user_id, title, tool.project, exclude=live.session_id, limit=1 if recent else 10)
        if title and not items:
            candidates = await controls.find_sessions(db, live.user_id, project=tool.project, limit=100)
            names = similar_names(title, (item.title for item in candidates))
            items = [item for name in names for item in candidates if item.title == name][:10]
        kind = 'listed' if listing and not recent else 'addressed'
        refs = tuple(SessionNotice(None, kind, context.clean(item.title, 80), item.id, None) for item in items)
        # Reverse substring and similarity hits are suggestions, never authorized destinations.
        suggestion = bool(title and refs and title.casefold() not in items[0].title.casefold())
        if live.turn.trace_lookup:
            await live.trace_lookup_result('sessions', matches=[r.title for r in refs], suggestion=suggestion)
        if suggestion:
            return menu_prompt(live, refs, tool, text)
        if listing:
            live.references = refs
            if refs and recent:
                return f'Zuletzt war „{refs[0].title}“ aktiv.'
            if refs:
                return 'Weitere Sessions: ' + ' '.join(f'{i}: {r.title or "Ohne Titel"}.' for i, r in enumerate(refs, 1))
    elif tool.target == 'current':
        return SessionNotice(None, 'current', '', live.session_id, None)
    else:
        refs = live.references
    if not refs:
        if tool.project and not live.carplay and not live.question:
            return await project_reply(db, live, tool.project, text)
        if listing:
            return await lookup_reply(db, live, 'Ich habe keine weitere passende Session gefunden.', text)
        return await lookup_reply(db, live, 'Keine eindeutige Session gefunden. Wie heißt der Chat oder das Projekt?', text)
    if len(refs) > 1 or (not title and (tool.project or choose)):
        return menu_prompt(live, refs, tool, text)
    return refs[0]

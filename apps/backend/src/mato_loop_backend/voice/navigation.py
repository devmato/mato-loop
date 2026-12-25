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
    Project,
    UserAccount,
    VoiceConnection,
)
from mato_loop_backend.notifications import NotificationService, SessionNotice
from mato_loop_backend.search import GlobalSearchService, ProjectSearchResult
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


async def switch(coordinator, db: AsyncSession, live, session_id: UUID, *, expected_title=None) -> None:
    from mato_loop_backend.voice.service import owned_chat, resolve

    if (live.carplay and not live.carplay_navigation) or live.phase in {'starting', 'ended', 'closing'}:
        raise SessionServiceError(409, 'voice.notActive')
    if session_id == live.session_id:
        changed(live, await owned_chat(db, session_id, live.user_id))
        return
    target = await coordinator.prepare_chat(db, session_id, live.user_id)
    if expected_title is not None and (target.title != expected_title or (
            len(live.projects) == 1 and live.projects[0].id != target.project_id)):
        raise SessionServiceError(409, 'session.notFound')
    _, _, _, binding, _ = await resolve(db, target, live.model_id)
    if binding != live.binding:
        raise SessionServiceError(409, 'voice.bindingChanged')
    await asyncio.to_thread(SessionStorage().provision, target.id, target.project_id, user_id=live.user_id)
    record = await db.get(VoiceConnection, live.id, populate_existing=True, with_for_update=True)
    if (not record or record.user_id != live.user_id or record.session_id != live.session_id
            or record.status != 'active' or record.lease_until <= datetime.now(UTC) or live.phase in {'ended', 'closing'}):
        raise SessionServiceError(409, 'voice.notActive')
    previous = await db.get(ChatSession, live.session_id)
    record.session_id = target.id
    await db.commit()
    live.reset_output('switch')
    live.projects = tuple(p for p in live.projects if p.id == target.project_id)
    live.references = (SessionNotice(None, 'previous', context.clean(previous.title, 80), live.session_id, None),)
    live.session_id = session_id
    # Plain pairs retain conversational continuity but cannot be cited in work for another chat.
    live.history = type(live.history)(((u, a) for u, a in live.history if u and a), maxlen=live.history.maxlen)
    live.turns.clear()
    live.user_speaking = False
    live.confirm_until = 0
    live.question = live.confirmation = None
    live.active_voice_approval = live.repeat_approval = None
    live.notified_approvals.clear()
    live.notified_questions.clear()
    if live.internal:
        live.internal.reset_input()
    if live.playback:
        await coordinator.interrupt(live)
    changed(live, target)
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
            return steering.failure(message.error_code)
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
        return Reply(spoken, 'notification', ref.message_id if spoken != controller._UNSPEAKABLE else None)
    if spoken == controller._UNSPEAKABLE:
        return ''
    return excerpt(spoken)


def excerpt(spoken: str) -> str:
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
        return tool.view == 'current' or (live.carplay_navigation and tool.view in {'sessions', 'recent', 'listed'})
    if isinstance(tool, controller.Switch):
        return live.carplay_navigation and not tool.create
    if isinstance(tool, controller.Respond):
        return tool.action == 'repeat' or (tool.action in {'reply', 'replace'} and not run)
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


async def read(db, live, target, ref, tool, run, text):
    if tool.view == 'status':
        if run:
            status = steering.progress(run)
        elif await delegation.automation_active(db, target.id):
            status = 'Eine Automation ist aktiv. Wir können weiterreden.'
        else:
            rows = await controls.work_rows(db, live.user_id, ChatSession.id == target.id, limit=1)
            status = controls.RUN_LABELS[rows[0].status] + '.' if rows else steering.progress(None)
        name = ref.title if target.id != live.session_id else ''
        return await lookup_reply(db, live, status, text, name=name)
    if not ref.message_id and not ref.id:
        latest = await db.scalar(select(AgentRun.result_message_id).where(
            AgentRun.session_id == target.id, AgentRun.parent_run_id.is_(None), AgentRun.result_message_id.is_not(None),
        ).order_by(AgentRun.completed_at.desc(), AgentRun.id.desc()).limit(1))
        ref = replace(ref, message_id=latest)
        if not latest:
            return await lookup_reply(db, live, 'Es liegt noch kein Ergebnis vor.')
    return await notice_content(db, live, ref) or 'Bitte prüfe die Rückmeldung in der zugehörigen Session.'


async def menu_prompt(db, live, refs, tool, text, *, project_question=''):
    if live.question:
        return 'Bitte nenne beim Abbrechen den genauen Sessiontitel. Deine Auswahl bleibt offen.'
    if project_question:
        prompt = project_question
        labels = [ref.name for ref in refs]
    else:
        prompt = 'Welche Rückmeldung soll ich vorlesen?' if isinstance(tool, controller.Read) and tool.view == 'result' else 'Welche Session meinst du?'
        labels = [ref.title or 'Ohne Titel' for ref in refs]
    if len(labels) == 1:
        labels.append('Abbrechen')
    if len(set(map(questions.phrase, labels))) != len(labels):
        labels = [f'{label}, Treffer {i}' for i, label in enumerate(labels, 1)]
    # Interpret follow-ups against the question the caller actually heard.
    spoken = (controller.plain_answer(f'Meinst du „{labels[0]}“?') if len(refs) == 1 else
              await lookup_reply(db, live, prompt, labels=labels, choice=True))
    if spoken == controller._UNSPEAKABLE:
        return spoken
    question = QuestionArguments.model_validate({'questions': [{
        'id': 'navigation', 'header': 'Auswahl', 'question': spoken,
        'type': 'single_choice', 'allow_custom': False, 'options': [{'label': label} for label in labels],
    }]})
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
        return q.question
    live.question = None
    if turn.options[0] > len(menu.choices):
        return 'Abgebrochen.'
    return menu.tool, menu.text, menu.choices[turn.options[0] - 1]


class Reply(str):
    """Keep the delivery receipt and privacy boundary with the exact text to speak."""

    def __new__(cls, text: str, origin: str = 'conversation', message_id: UUID | None = None):
        reply = super().__new__(cls, text)
        reply.origin = origin
        reply.message_id = message_id
        return reply


def spoken_list(answer, facts, labels, *, choice, full):
    # Match longer titles before their prefixes. Keep duplicates and the host's order.
    names = [name.rstrip(' .?!…') or name for name in labels]
    pattern = '|'.join(map(re.escape, sorted(names, key=len, reverse=True)))
    mentioned = re.findall(r'(?<!\w)(?:' + pattern + r')(?!\w)', answer)
    if mentioned == names and (not choice or answer.endswith('?')):
        return controller.plain_answer(re.sub(r'([.?!])[.,](?=\s|$)', r'\1', answer)), False
    if not (choice or full) and len(labels) > 1:
        if answer.endswith('?') and mentioned == names[:len(mentioned)]:
            return controller.plain_answer(answer), True
        return f'Ich habe {len(labels)} Treffer. Soll ich dir alle vorlesen?', True
    titles = [s if s.endswith(('.', '!', '?', '…')) else s + '.' for s in labels]
    return controller.plain_answer(' '.join([facts if facts.endswith('?') else facts + '.', *titles])), False


async def lookup_reply(db, live, facts, text='', *, name='', labels=(), choice=False, full=False):
    data = {'result': facts}
    if labels:
        data['items'] = labels
        instructions = controller.PHONE_STYLE + ' No markdown, numbering, greetings or claims of action. '
        if choice:
            instructions += 'Ask just one question including all options verbatim in order.'
        elif full:
            instructions += 'Say every title verbatim in order as continuous prose with natural pauses. No commentary.'
        else:
            instructions += ('For many results, describe the topics in one short sentence and ask whether to read the whole list. '
                             'For few results or an explicit full reading, name every item verbatim in order. Never claim actions.')
            data['question'] = text
    else:
        if name:
            data['name'] = name
        instructions = (controller.SPEAKING_STYLE + ' Use only the supplied facts. Never claim actions. '
                        'Answer briefly. Preserve names, counts and status. Do not add questions.')
    answer = controller.spoken_reply(await steering.dialogue(db, live, instructions, **data))
    if labels:
        answer, offer = spoken_list(answer, facts, labels, choice=choice, full=full)
        if offer and answer != controller._UNSPEAKABLE:
            live.list_offer = answer
    elif not answer and isinstance(facts, list):
        answer = controller.plain_answer(' '.join(f"{row['title']}: {row['status']}." for row in facts))
    elif not answer or name not in answer:
        answer = f'„{name}“: {facts}' if name and name not in facts else facts
    if choice:
        return answer
    await live.trace_lookup_result('answer', facts=facts, answer=answer)
    return Reply(answer, 'navigation')


async def listed_reply(db, live, text):
    # Use the same order even if activity changed since the overview.
    from mato_loop_backend.voice.service import owned_chat

    if live.references and live.references[0].kind == 'listed':
        try:
            for ref in live.references:
                await owned_chat(db, ref.session_id, live.user_id)
        except SessionServiceError:
            live.references = ()
            return 'Die Liste hat sich geändert. Bitte frag noch einmal danach.'
        return await lookup_reply(db, live, 'Weitere Sessions', text, labels=[r.title or 'Ohne Titel' for r in live.references], full=True)
    if live.projects and not live.references and not live.carplay:
        rows = await db.execute(select(Project.id, Project.name).where(
            Project.user_id == live.user_id, Project.id.in_([p.id for p in live.projects]),
            Project.archived_at.is_(None), Project.delete_at.is_(None),
        ))
        if dict(rows.all()) == {p.id: p.name for p in live.projects}:
            return await lookup_reply(db, live, 'Projekte', text, labels=[p.name for p in live.projects], full=True)
    return 'Bitte frag noch einmal nach der Liste.'


def similar_names(query, names):
    candidates = {name.casefold(): name for name in names if name and context.clean(name, 240) == name}
    return [candidates[key] for key in get_close_matches(query.casefold(), candidates, n=3, cutoff=.75)]


def listed(refs, number, name):
    """Use the spoken list, not a fresh search or a newly sorted result."""
    if number is not None:
        return refs[number - 1] if not name and 1 <= number <= len(refs) else None
    if name:
        matches = [r for r in refs if (r.name if isinstance(r, ProjectSearchResult) else r.title).casefold() == name.casefold()]
        if len(matches) == 1:
            return matches[0]
    return None


async def found_chat(db, live, ref, text):
    from mato_loop_backend.voice.service import owned_chat

    target = await owned_chat(db, ref.session_id, live.user_id)
    if (target.title != ref.title or controller.plain_answer(ref.title) != ref.title
            or (len(live.projects) == 1 and live.projects[0].id != target.project_id)):
        live.references = ()
        return 'Bitte prüfe den Sessiontitel im Chat.'
    if target.id == live.session_id:
        return await lookup_reply(db, live, 'Bereits geöffnet', text, name=ref.title)
    if live.carplay:
        return await lookup_reply(db, live, 'Session gefunden', text, name=ref.title)
    # This is an offer, not an instruction to the conversation model to open a chat.
    live.confirmation, live.confirm_until = ('open', str(target.id)), 0
    return f'Ja, die Session „{ref.title}“ gibt es. Soll ich sie öffnen?'


async def project_target(db, live, tool, text, selected=None, *, fallback='') -> ProjectSearchResult | str | None:
    name = selected.name if selected else fallback or tool.project
    matches = await GlobalSearchService.projects(db, owner_id=live.user_id, query=name, active_only=True)
    rows = tuple(p for p in matches if p.name and context.clean(p.name, 240) == p.name)
    exact = tuple(p for p in rows if p.name.casefold() == name.casefold())
    if fallback and not exact:
        return None
    live.references = live.projects = ()
    if selected and (len(exact) != 1 or exact[0].id != selected.id):
        return 'Das Projekt hat sich geändert. Bitte nenne es erneut.'
    if len(exact) > 1:
        return f'Es gibt mehrere Projekte mit dem Namen „{name}“. Bitte wähle es am Bildschirm aus.'
    creating = isinstance(tool, controller.Switch) and tool.create
    if not exact and (name or creating) and not live.carplay and not live.question:
        if name and not rows:
            candidates = await GlobalSearchService.projects(db, owner_id=live.user_id, query='', limit=100, active_only=True)
            names = similar_names(name, (p.name for p in candidates))
            rows = tuple(p for n in names for p in candidates if p.name == n)
        choices = tuple(p for p in (rows[:3] if name else rows) if len(p.name) <= 180)
        if choices:
            await live.trace_lookup_result('projects', suggestions=[p.name for p in choices])
            prompt = 'Welches Projekt meinst du?' if name else 'In welchem Projekt möchtest du einen neuen Chat anlegen?'
            return await menu_prompt(db, live, choices, tool, text, project_question=prompt)
        if rows:
            return 'Bitte nenne den vollständigen Projektnamen zusammen mit deiner Anfrage.'
    live.projects = exact if name else rows
    await live.trace_lookup_result('projects', matches=[{'name': p.name, 'chats': p.session_count} for p in live.projects])
    if not live.projects:
        return await lookup_reply(db, live, 'Kein passendes Projekt gefunden.', text)
    if not name and len(rows) > 1:
        return await lookup_reply(db, live, 'Projekte', text, labels=[p.name for p in rows])
    project, = live.projects
    if isinstance(tool, controller.Sessions) and tool.view == 'projects':
        count = project.session_count
        chats = 'noch keine Chats' if not count else 'einen Chat' if count == 1 else f'{count} Chats'
        return await lookup_reply(db, live, f'Das Projekt „{project.name}“ gibt es. Es hat {chats}.', text, name=project.name)
    if isinstance(tool, controller.Switch) and not live.carplay and (creating or (not project.session_count and (fallback or not tool.title))):
        return confirm_create(live, project)
    return project


async def create_chat(coordinator, db, live, project_id, operation_id):
    # Bind the spoken name and exact ID under the same lock as ordinary creation.
    name = await db.scalar(select(Project.name).where(
        Project.user_id == live.user_id, Project.id == project_id, Project.archived_at.is_(None), Project.delete_at.is_(None),
    ).with_for_update())
    if len(live.projects) != 1 or live.projects[0].id != project_id or live.projects[0].name != name:
        live.projects = ()
        return 'Das Projekt hat sich geändert. Ich habe keinen Chat angelegt.'
    try:
        target = await controls.create_chat(db, await db.get(UserAccount, live.user_id), project_id=project_id, creation_id=operation_id)
        await switch(coordinator, db, live, target)
    except SessionServiceError as exc:
        live.diagnostic('voice.navigation', reason=exc.code, turnId=str(live.turn_id))
        return 'Ich konnte den neuen Chat nicht öffnen.'
    return f'Du bist jetzt in einem neuen Chat im Projekt „{name}“.'


def confirm_create(live, project):
    if controller.plain_answer(project.name) != project.name:
        return 'Bitte öffne den neuen Chat am Bildschirm.'
    live.confirmation, live.confirm_until = ('create', str(project.id)), 0
    prefix = '' if project.session_count else 'Dort gibt es noch keinen Chat. '
    return prefix + f'Soll ich im Projekt „{project.name}“ einen neuen Chat anlegen und öffnen?'


async def chat_target(db, live, tool, text, project, title):
    listing = isinstance(tool, controller.Sessions)
    recent = listing and tool.view == 'recent'
    project_id = project.id if project else None
    exclude = live.session_id if recent or not project else None
    items = await controls.find_sessions(db, live.user_id, title, project_id=project_id, exclude=exclude, limit=1 if recent else 10)
    if title and not items and not project and isinstance(tool, controller.Switch) and not live.carplay:
        # A bare name prefers a matching chat, then an exact project, then suggestions.
        project = await project_target(db, live, tool, text, fallback=title)
        if isinstance(project, str):
            return project
        if project:
            title = ''
            items = await controls.find_sessions(db, live.user_id, project_id=project.id)
    if title and not items:
        candidates = await controls.find_sessions(db, live.user_id, project_id=project_id, limit=100)
        names = similar_names(title, (item.title for item in candidates))
        items = [item for name in names for item in candidates if item.title == name][:10]
    kind = 'listed' if listing and not recent else 'addressed'
    refs = tuple(SessionNotice(None, kind, context.clean(item.title, 80), item.id, None) for item in items)
    # Reverse substring and similarity hits are suggestions, never authorized destinations.
    suggestion = bool(title and refs and title.casefold() not in items[0].title.casefold())
    if live.turn.trace_lookup:
        await live.trace_lookup_result('sessions', matches=[r.title for r in refs], suggestion=suggestion)
    if listing:
        live.references = refs
        if refs and recent:
            return await lookup_reply(db, live, 'Zuletzt aktiv', text, name=refs[0].title)
        if refs:
            label = f'Chats in „{project.name}“' if project else 'Weitere Sessions'
            if title:
                exact = questions.phrase(items[0].title) == questions.phrase(title)
                if exact and len(refs) == 1:
                    return await found_chat(db, live, refs[0], text)
                label = 'Passende Sessions' if exact else 'Ähnliche Titel, kein exakter Treffer'
            return await lookup_reply(db, live, label, text, labels=[r.title or 'Ohne Titel' for r in refs])
    if refs:
        return refs[0] if title and not suggestion and len(refs) == 1 else await menu_prompt(db, live, refs, tool, text)
    if project:
        return await lookup_reply(db, live, f'In „{project.name}“ gibt es keinen passenden Chat.', text, name=project.name)
    if listing:
        return await lookup_reply(db, live, 'Ich habe keine weitere passende Session gefunden.', text)
    return await lookup_reply(db, live, 'Keine eindeutige Session gefunden. Wie heißt der Chat oder das Projekt?', text)


async def destination(db, live, tool, text, *, selected: SessionNotice | ProjectSearchResult | None = None) -> SessionNotice | str:
    if isinstance(selected, SessionNotice):
        return selected
    view = tool.view if isinstance(tool, controller.Sessions) else None
    if view == 'current':
        chat = await db.get(ChatSession, live.session_id)
        name = context.clean(chat.title, 80) or 'Ohne Titel'
        return await lookup_reply(db, live, 'Aktuelle Session', text, name=name)
    if view == 'listed':
        return await listed_reply(db, live, text)
    if view == 'work':
        rows = await controls.work_rows(db, live.user_id, ChatSession.parent_session_id.is_(None), limit=10)
        facts = [{'title': context.clean(row.title, 120) or 'Ohne Titel', 'status': controls.RUN_LABELS[row.status]} for row in rows]
        return await lookup_reply(db, live, facts or 'Keine offenen Aufgaben oder Ergebnisse aus den letzten 24 Stunden.')

    title = tool.title
    number = getattr(tool, 'project_number', None)
    selected = selected or listed(live.projects, number, tool.project)
    if number and not selected:
        return 'Welches Projekt meinst du? Bitte nenne den Namen.'
    switching = isinstance(tool, controller.Switch)
    create = switching and tool.create
    if ((switching or (view == 'sessions' and title)) and not (create or selected or tool.project)
            and live.references and live.references[0].kind == 'listed'):
        if chat := listed(live.references, getattr(tool, 'number', None), title):
            if not switching:
                await live.trace_lookup_result('sessions', matches=[chat.title], retained=True)
                return await found_chat(db, live, chat, text)
            return chat
        if title and len(live.projects) == 1:
            selected, = live.projects
    if switching and tool.number:
        return 'Bitte nenne die Session noch einmal beim Namen.'
    if selected or tool.project or view == 'projects' or create:
        project = await project_target(db, live, tool, text, selected)
        if isinstance(project, str):
            return project
        return await chat_target(db, live, tool, text, project, title)
    if view or title or (switching and tool.target == 'current'):
        live.projects = ()
        return await chat_target(db, live, tool, text, None, title)
    if tool.target == 'current':
        return SessionNotice(None, 'current', '', live.session_id, None)
    if not live.references:
        return await lookup_reply(db, live, 'Keine eindeutige Session gefunden. Wie heißt der Chat oder das Projekt?', text)
    return live.references[0] if len(live.references) == 1 else await menu_prompt(db, live, live.references, tool, text)

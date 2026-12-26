"""Connection-local navigation and quiet-boundary notices. No agent runs for UI choices."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from difflib import get_close_matches
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.run_contracts import AgentRunError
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
from mato_loop_backend.sessions.contracts import ContinueRunRequest, SendMessageRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.sessions.templates import load_template
from mato_loop_backend.settings import load_effective_agent_profiles
from mato_loop_backend.tools.arguments import QuestionArguments
from mato_loop_backend.voice import context, controller, delegation, questions, steering


def result_events(live, batch) -> None:
    # Only the notification service emits these IDs, after checking the source's
    # suppression policy. Keep no content, and never reconstruct events from chat history.
    for kind, message_id in batch:
        if kind != 'voice_result' or not message_id or message_id in live.missed_results:
            continue
        if len(live.missed_results) == live.missed_results.maxlen:
            live.pending_results.discard(live.missed_results[0])
        live.missed_results.append(message_id)
        if not live.focus:
            live.pending_results.add(message_id)


def focus(live, enabled: bool) -> str:
    if enabled and not live.focus:
        live.missed_before = None
    live.focus = enabled
    live.notice_since = datetime.now(UTC)
    live.notices_pending = False
    live.visible_requests.clear()
    # Leave the explicit lookup intact, but never replay the backlog automatically.
    live.pending_results.clear()
    live.milestones.intersection_update({live.session_id})
    live.events.append({'type': 'focus', 'enabled': enabled})
    return 'Ich habe den Fokusmodus aktiviert.' if enabled else 'Ich habe den Fokusmodus deaktiviert.'


def changed(live, target: ChatSession) -> None:
    live.events.append({'type': 'session.changed', 'sessionId': str(target.id), 'title': target.title,
                        'projectId': str(target.project_id) if target.project_id else None})


async def switch(coordinator, db: AsyncSession, live, session_id: UUID, *, expected_title=None) -> None:
    from mato_loop_backend.voice.service import owned_chat, resolve

    if live.phase in {'starting', 'ended', 'closing'}:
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
    # Keep complete conversation, not playback or transferable originals.
    live.history = type(live.history)((controller.Inherited(u, a) for u, a in live.history if u and a),
                                     maxlen=live.history.maxlen)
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
    from mato_loop_backend.voice.service import owned_chat, resolve

    now = datetime.now(UTC)
    fetch = requested or (live.notices_pending and not live.focus)
    before = live.missed_before if requested else None
    if not before:
        live.notices_pending = False
    results = set(live.missed_results) if requested else live.pending_results.copy()
    rows = await NotificationService.session_notices(
        db, live.user_id, live.session_id, limit=11, since=None if requested else live.notice_since, through=now,
        results=results, before=before,
    ) if fetch else []
    more = len(rows) > 10
    rows = rows[:10]
    if fetch and not before:
        if more and not requested:
            live.pending_results.difference_update(row.message_id for row in rows)
            live.notices_pending |= bool(live.pending_results and not live.focus)
        else:
            live.pending_results.difference_update(results)
    if requested:
        live.missed_before = (rows[-1].created_at, rows[-1].id) if more else None
        await live.trace_lookup_result('notifications', count=len(rows), more=more)
    updates = []
    refs = []
    progress = {}
    for row in rows:
        label = context.clean(row.title, 80) or 'einer anderen Session'
        refs.append(replace(row, title=label))
        update = {'session': label, 'kind': row.kind}
        updates.append(update)
        if row.message_id:
            facts, result, _ = await context.work(db, live, row.session_id)
            if facts['status'] in service.ACTIVE_RUN_STATUSES or (result and row.message_id != result):
                update.update(earlierAnswer=True, currentStatus=facts['status'], step=facts.get('step'))
                if not requested:
                    continue
        if row.message_id or row.kind == 'agent.notice' or (requested and row.kind == 'automation.webhook'):
            spoken = await notice_content(db, live, row)
            if spoken and spoken != controller._UNSPEAKABLE:
                update['report'] = await controller.summary_source(spoken, pseudonymize=True, limit=5000 // len(rows))
    if not requested:
        for session_id in tuple(live.milestones):
            if len(refs) == 10:
                break
            live.milestones.discard(session_id)
            if any(r.session_id == session_id for r in refs) or live.focus and session_id != live.session_id:
                continue
            try:
                target = await owned_chat(db, session_id, live.user_id)
                if target.parent_session_id or (await resolve(db, target, live.model_id))[3] != live.binding:
                    continue
                facts, _, _ = await context.work(db, live, session_id, record=progress)
            except SessionServiceError:
                continue
            if (facts['status'] != 'running' or facts.get('automation') or not facts.get('step')
                    or facts.get('changedSinceQuery') == []):
                progress.pop(session_id, None)
                continue
            title = context.clean(target.title, 80) or 'Laufender Auftrag'
            refs.append(SessionNotice(None, 'progress', title, session_id, None))
            updates.append({'session': title, 'kind': 'progress', 'step': facts['step'],
                            'completedSteps': facts['completedSteps'], 'changes': facts.get('changedSinceQuery')})
    if not updates:
        return await lookup_reply(live, 'Ich habe keine weiteren Rückmeldungen aus anderen Sessions.') if requested else ''
    if not requested and live.focus and any(r.session_id != live.session_id for r in refs):
        return ''
    if requested:
        live.references = tuple(refs)
    if rows and not before:
        live.notice_since = now
    # A summary can omit any member of a bundle. Keep every reference available
    # for follow-ups without advancing the observation baseline for those steps.
    if len(refs) > 1:
        progress.clear()
    data = {'updates': updates, 'more': more}
    if live.discussed:
        data['discussed'] = live.discussed.title
    return Reply(json.dumps(data, ensure_ascii=False), 'notification', summarize=True, progress=progress, sources=tuple(refs))


async def notice_content(db, live, ref):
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
            Notification.kind.in_(('agent.notice', 'automation.webhook', 'automation.notice')),
        ))
    if not source or len(source) > 128_000:
        return ''
    spoken = await asyncio.to_thread(controller.plain_answer, source, narration=True)
    return Reply(spoken, 'notification', ref.message_id if spoken != controller._UNSPEAKABLE else None)


async def confirm_stop(db, live, target, run):
    if not run:
        return 'Eine Automation kann ich nicht stoppen.' if await delegation.automation_active(db, target.id) else 'Im Moment läuft kein Auftrag.'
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
                    return 'Ich habe den Auftrag gestoppt.'
        except SessionServiceError:
            pass
    return 'Der Auftrag hat sich geändert. Ich habe nichts gestoppt.'


async def enqueue(db, live, target, operation_id, text, tool):
    from mato_loop_backend.sessions.message_queue import enqueue as add_to_queue
    from mato_loop_backend.sessions.message_queue import schedule_delivery

    if text.lstrip().startswith('/') or controller.protected(text):
        return 'Ich kann das nicht per Sprache einreihen. Bitte sende es direkt im Chat.'
    await add_to_queue(db, target, operation_id, {
        'content': text, '_voice': True, 'agent_profile_id': str(target.agent_profile_id),
        '_voice_context': [pair._asdict() for pair in tool._dialogue],
    })
    await db.commit()
    schedule_delivery(target.id)
    return 'Ich habe den Auftrag eingereiht.'


async def send(db, live, target, text, operation_id, run, tool):
    if text.lstrip().startswith('/') or controller.protected(text):
        return 'Ich kann das nicht per Sprache senden. Bitte sende es direkt im Chat.'
    label = context.clean(target.title, 80) or 'der anderen Session'
    if run and tool.relation in {'refine', 'replace'}:
        receipt = await service.continue_run(
            target.id, run.id, ContinueRunRequest(content=text, message_id=operation_id),
            await db.get(UserAccount, live.user_id), db, attachments=None, owned_session_query=service.get_owned_session,
            message_serializer=message_payload, voice=True,
        )
        if receipt.get('requiresUi'):
            return f'Ich brauche in „{label}“ noch deine Entscheidung.'
        return f'Ich habe deine Nachricht an den laufenden Auftrag in „{label}“ übermittelt.'
    receipt = await service.send_message(
        target.id, SendMessageRequest(content=text, run_id=operation_id, enqueue=run is not None or tool.relation == 'queue'),
        await db.get(UserAccount, live.user_id), db, attachments=None, owned_session_query=service.get_owned_session, voice=True,
        duplicate_submission=controls.duplicate_submission, message_serializer=message_payload,
    )
    live.references = (SessionNotice(None, 'sent', label, target.id, None),)
    action = 'eingereiht' if receipt.get('queued') else 'gestartet'
    return f'Ich habe den Auftrag in „{label}“ {action}.'


def status_line(facts):
    status = facts['status']
    if facts.get('automation'):
        label = 'Automation: ' + controls.RUN_LABELS.get(status, 'Kein laufender Auftrag')
    else:
        label = {
            'waiting_approval': 'Ich warte auf deine Freigabe', 'waiting_input': 'Ich warte auf deine Antwort',
            'queued': 'Ich habe die Nachricht in der Warteschlange', 'running': 'Ich arbeite gerade daran',
            'completed': 'Ich bin damit fertig', 'failed': 'Ich konnte die Arbeit nicht abschließen',
        }.get(status, 'Im Moment läuft kein Auftrag')
    step = facts.get('step') or facts.get('activity')
    return f'{label}. Aktueller Schritt: {step}.' if step else label + '.'


async def read(db, live, target, ref, tool):
    facts, result, previous = await context.work(db, live, target.id, record=live.observed)
    name = context.clean(target.title, 80) if target.id != live.session_id else ''
    if tool.view == 'status' or (facts['status'] in service.ACTIVE_RUN_STATUSES and tool.view != 'previous'):
        return await lookup_reply(live, status_line(facts), name=name)
    if tool.view == 'previous':
        result = previous
    elif ref.message_id or ref.kind in {'agent.notice', 'automation.webhook'}:
        result = ref.message_id  # A notice identifies one exact answer, not the newest one.
    if not result and (tool.view == 'previous' or ref.kind not in {'agent.notice', 'automation.webhook'}):
        return await lookup_reply(live, 'Es liegt noch kein Ergebnis vor.', name=name)
    answer = await notice_content(db, live, replace(ref, message_id=result))
    if answer and tool.view == 'summary' and answer != controller._UNSPEAKABLE:
        return Reply(answer, 'notification', result, summarize=True)
    return answer or 'Bitte prüfe die Rückmeldung in der zugehörigen Session.'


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
    spoken = controller.plain_answer(f'Meinst du „{labels[0]}“?' if len(refs) == 1 else f'{prompt} ' + ', '.join(labels))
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

    def __new__(cls, text: str, origin: str = 'conversation', message_id: UUID | None = None, *,
                summarize=False, progress=None, exact=False, sources=()):
        reply = super().__new__(cls, text)
        reply.origin = origin
        reply.message_id = message_id
        reply.summarize = summarize
        reply.progress = progress
        reply.exact = exact
        reply.sources = sources
        return reply


async def lookup_reply(live, facts, *, name='', labels=(), full=False):
    """Exact labels and positions are data. Never pay for a rewrite and parse it back."""
    if isinstance(facts, list):
        answer = ' '.join(f"{row['title']}: {row['status']}." for row in facts)
    elif labels and len(labels) > 3 and not full:
        answer = live.list_offer = f'{facts}: {len(labels)} Treffer. Soll ich dir alle vorlesen?'
    elif labels:
        answer = facts + ': ' + ' '.join(s if s.endswith(('.', '!', '?', '…')) else s + '.' for s in labels)
    else:
        answer = f'„{name}“: {facts}' if name and name not in facts else facts
    answer = controller.plain_answer(answer)
    await live.trace_lookup_result('answer', facts=facts, answer=answer)
    return Reply(answer, 'navigation', exact=bool(labels) or isinstance(facts, list))


async def listed_reply(db, live):
    # Use the same order even if activity changed since the overview.
    from mato_loop_backend.voice.service import owned_chat

    if live.references and live.references[0].kind == 'listed':
        try:
            for ref in live.references:
                await owned_chat(db, ref.session_id, live.user_id)
        except SessionServiceError:
            live.references = ()
            return 'Die Liste hat sich geändert. Bitte frag noch einmal danach.'
        return await lookup_reply(live, 'Weitere Sessions', labels=[r.title or 'Ohne Titel' for r in live.references], full=True)
    if live.projects and not live.references:
        rows = await db.execute(select(Project.id, Project.name).where(
            Project.user_id == live.user_id, Project.id.in_([p.id for p in live.projects]),
            Project.archived_at.is_(None), Project.delete_at.is_(None),
        ))
        if dict(rows.all()) == {p.id: p.name for p in live.projects}:
            return await lookup_reply(live, 'Projekte', labels=[p.name for p in live.projects], full=True)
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


async def found_chat(db, live, ref):
    from mato_loop_backend.voice.service import owned_chat

    target = await owned_chat(db, ref.session_id, live.user_id)
    if (target.title != ref.title or controller.plain_answer(ref.title) != ref.title
            or (len(live.projects) == 1 and live.projects[0].id != target.project_id)):
        live.references = ()
        return 'Bitte prüfe den Sessiontitel im Chat.'
    if target.id == live.session_id:
        return await lookup_reply(live, 'Bereits geöffnet', name=ref.title)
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
    if not exact and (name or creating) and not live.question:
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
        return await lookup_reply(live, 'Kein passendes Projekt gefunden.')
    if not name and len(rows) > 1:
        return await lookup_reply(live, 'Projekte', labels=[p.name for p in rows])
    project, = live.projects
    if isinstance(tool, controller.Sessions) and tool.view == 'projects':
        count = project.session_count
        chats = 'noch keine Chats' if not count else 'einen Chat' if count == 1 else f'{count} Chats'
        return await lookup_reply(live, f'Das Projekt „{project.name}“ gibt es. Es hat {chats}.')
    if isinstance(tool, controller.Switch) and (creating or (not project.session_count and (fallback or not tool.title))):
        return await confirm_create(db, live, tool, text, project)
    return project


@dataclass(frozen=True, slots=True)
class CreateRequest:
    source_id: UUID
    project_id: UUID | None
    project_name: str
    defaults: tuple = field(repr=False)
    profile_id: UUID
    profile_name: str
    text: str = field(repr=False)
    dialogue: tuple[controller.Dialogue, ...] = field(repr=False)

    @property
    def destination(self) -> str:
        return f'im Projekt „{self.project_name}“' if self.project_id else 'ohne Projekt'


async def _creation_request(db, live, project_id, profile_name, text, dialogue, *, lock=False) -> CreateRequest:
    project = None
    if project_id:
        query = select(Project).where(
            Project.user_id == live.user_id, Project.id == project_id, Project.archived_at.is_(None), Project.delete_at.is_(None),
        )
        project = await db.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)
        if project is None:
            raise SessionServiceError(404, 'project.notFound')
    template = await load_template(db, live.user_id, project.default_session_template_id if project else None)
    profiles = await load_effective_agent_profiles(db, live.user_id, for_update=lock)
    matches = [p for p in profiles.profiles if p.enabled and p.id in template.agent_ids and (
        p.name.casefold() == profile_name.casefold() if profile_name else p.id == template.start_agent_id
    )]
    if len(matches) != 1:
        raise SessionServiceError(409, 'agentProfile.selectedUnavailable')
    profile, = matches
    defaults = (template.id, template.start_agent_id, template.model_id, template.agent_models.get(profile.id), template.worktrees_enabled)
    if project:
        defaults += (project.default_execution_agent_id, project.default_current_directory, project.git_workspace_mode)
    return CreateRequest(live.session_id, project_id, project.name if project else '', defaults, profile.id, profile.name, text, dialogue)


async def confirm_create(db, live, tool, text, project=None):
    if tool.start_work and (not text or text.startswith('/') or controller.protected(text)):
        return 'Bitte öffne den neuen Chat am Bildschirm.'
    if len(set(tool.turns)) != len(tool._dialogue) or (tool._dialogue and not tool.start_work):
        return controller._CLARIFY.reply
    try:
        request = await _creation_request(
            db, live, project.id if project else None, tool.profile, text if tool.start_work else '', tool._dialogue,
        )
    except SessionServiceError as exc:
        if exc.code == 'agentProfile.selectedUnavailable':
            return 'Ich konnte das Profil für diesen Chat nicht eindeutig auswählen. Bitte wähle es am Bildschirm aus.'
        raise
    if project and request.project_name != project.name:
        return 'Das Projekt hat sich geändert. Bitte nenne es erneut.'
    if any(controller.plain_answer(name) != name for name in (request.project_name, request.profile_name) if name):
        return 'Bitte öffne den neuen Chat am Bildschirm.'
    live.confirmation, live.confirm_until = ('create', request), 0
    prefix = 'Dort gibt es noch keinen Chat. ' if project and not project.session_count else ''
    profile = f' mit dem Profil „{request.profile_name}“' if request.text or tool.profile else ''
    action = 'anlegen und öffnen'
    if request.text:
        share = ', die ausgewählten Teile unseres Gesprächs dorthin übertragen' if request.dialogue else ''
        action = f'anlegen, öffnen{share} und dort deinen gesprochenen Auftrag starten'
    return prefix + f'Soll ich {request.destination} einen neuen Chat{profile} {action}?'


async def create_chat(coordinator, db, live, request: CreateRequest, operation_id):
    if not isinstance(request, CreateRequest) or live.session_id != request.source_id:
        return 'Nicht bestätigt. Bitte nenne die Aktion erneut.'
    try:
        current = await _creation_request(
            db, live, request.project_id, request.profile_name, request.text, request.dialogue, lock=True,
        )
        if current != request:
            raise SessionServiceError(409, 'session.queueContextChanged')
        target = await controls.create_chat(
            db, await db.get(UserAccount, live.user_id), project_id=request.project_id,
            agent_profile_id=request.profile_id, creation_id=operation_id,
        )
        chat = await db.get(ChatSession, target)
        if chat.project_id != request.project_id or chat.agent_profile_id != request.profile_id:
            raise SessionServiceError(409, 'session.queueContextChanged')
        binding = _work_binding(chat)
        await switch(coordinator, db, live, target)
    except SessionServiceError as exc:
        live.projects = ()
        live.diagnostic('voice.navigation', reason=exc.code, turnId=str(live.turn_id))
        if exc.code in {'session.queueContextChanged', 'project.notFound', 'agentProfile.selectedUnavailable'}:
            return 'Das Projekt oder Profil hat sich geändert. Ich habe keinen Chat angelegt.'
        return 'Ich konnte den neuen Chat nicht öffnen.'
    reply = f'Du bist jetzt in einem neuen Chat {request.destination}.'
    if not request.text:
        return reply

    # The switch and the voice reservation each commit. Recheck the new chat
    # after both boundaries; never continue work that appeared in the meantime.
    async def revalidate(current_db):
        record = await coordinator.validate(current_db, live, lock=True)
        if (record.session_id != target or record.status != 'active' or live.phase in {'closing', 'ended'}
                or _work_binding(await current_db.get(ChatSession, target)) != binding):
            raise SessionServiceError(409, 'session.queueContextChanged')
        return record

    try:
        receipt = await delegation.submit(
            db, await revalidate(db), operation_id, request.text, expected_run=None, revalidate=revalidate,
            voice_context=[pair._asdict() for pair in request.dialogue],
        )
    except (SessionServiceError, AgentRunError) as exc:
        live.diagnostic('voice.navigation', reason=exc.code, turnId=str(live.turn_id))
        return f'{reply} {steering.failure(exc.code)}'
    if error := receipt.get('error'):
        return f"{reply} {steering.failure(error['code'])}"
    if not receipt.get('runId') or receipt.get('requiresUi'):
        return f'{reply} Ich konnte den Auftrag nicht starten.'
    live.turn.request = context.clean(request.text, 350)
    live.bind_request(UUID(receipt['runId']), live.turn, controller.Send(target='current'))
    live.remember((request.text, ''))
    return f'{reply} Ich habe mit der Arbeit begonnen.'


def _work_binding(chat):
    return (chat.project_id, chat.agent_profile_id, chat.model_config_id, chat.trust_level, chat.preferred_execution_agent_id,
            chat.current_directory, chat.workspace_mode)


async def chat_target(db, live, tool, text, project, title):
    listing = isinstance(tool, controller.Sessions)
    recent = listing and tool.view == 'recent'
    project_id = project.id if project else None
    exclude = live.session_id if recent or not project else None
    items = await controls.find_sessions(db, live.user_id, title, project_id=project_id, exclude=exclude, limit=1 if recent else 10)
    if title and not items and not project and isinstance(tool, controller.Switch):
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
            live.discussed = refs[0]
            facts, _, _ = await context.work(db, live, refs[0].session_id, record=live.observed)
            return await lookup_reply(live, 'Zuletzt aktiv. ' + status_line(facts), name=refs[0].title)
        if refs:
            label = f'Chats in „{project.name}“' if project else 'Weitere Sessions'
            if title:
                exact = questions.phrase(items[0].title) == questions.phrase(title)
                if exact and len(refs) == 1:
                    return await found_chat(db, live, refs[0])
                label = 'Passende Sessions' if exact else 'Ähnliche Titel, kein exakter Treffer'
            return await lookup_reply(live, label, labels=[r.title or 'Ohne Titel' for r in refs])
    if refs:
        return refs[0] if title and not suggestion and len(refs) == 1 else await menu_prompt(db, live, refs, tool, text)
    if project:
        return await lookup_reply(live, f'In „{project.name}“ gibt es keinen passenden Chat.')
    if listing:
        return await lookup_reply(live, 'Ich habe keine weitere passende Session gefunden.')
    return await lookup_reply(live, 'Keine eindeutige Session gefunden. Wie heißt der Chat oder das Projekt?')


async def destination(db, live, tool, text, *, selected: SessionNotice | ProjectSearchResult | None = None) -> SessionNotice | str:
    if isinstance(tool, controller.Switch) and tool.create and tool.standalone:
        if selected or tool.project or tool.project_number or tool.number:
            return controller._CLARIFY.reply
        live.projects = live.references = ()
        return await confirm_create(db, live, tool, text)
    if isinstance(selected, SessionNotice):
        return selected
    view = tool.view if isinstance(tool, controller.Sessions) else None
    if view == 'current':
        chat = await db.get(ChatSession, live.session_id)
        name = context.clean(chat.title, 80) or 'Ohne Titel'
        return await lookup_reply(live, 'Aktuelle Session', name=name)
    if view == 'listed':
        return await listed_reply(db, live)
    if view == 'work':
        rows = await controls.work_rows(db, live.user_id, ChatSession.parent_session_id.is_(None), limit=10)
        facts = [{'title': context.clean(row.title, 120) or 'Ohne Titel', 'status': controls.RUN_LABELS[row.status]} for row in rows]
        return await lookup_reply(live, facts or 'Keine offenen Aufgaben oder Ergebnisse aus den letzten 24 Stunden.')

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
                return await found_chat(db, live, chat)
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
        return await lookup_reply(live, 'Keine eindeutige Session gefunden. Wie heißt der Chat oder das Projekt?')
    return live.references[0] if len(live.references) == 1 else await menu_prompt(db, live, live.references, tool, text)

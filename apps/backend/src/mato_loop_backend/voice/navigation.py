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
from mato_loop_backend.notifications import NOTICE_BODY_KINDS, NotificationService, SessionNotice
from mato_loop_backend.search import GlobalSearchService, ProjectSearchResult
from mato_loop_backend.sessions import controls, message_queue, service
from mato_loop_backend.sessions.contracts import ContinueRunRequest, SendMessageRequest
from mato_loop_backend.sessions.serialization import message_payload
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.sessions.templates import load_template
from mato_loop_backend.settings import load_effective_agent_profiles
from mato_loop_backend.tools.arguments import QuestionItem
from mato_loop_backend.voice import Reply, context, controller, delegation, outcome, questions
from mato_loop_backend.voice.steering import failure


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
    return outcome('focus_changed', enabled=enabled, trusted=True)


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
    live.history = type(live.history)((controller.Inherited(*p) for p in live.history
                                      if isinstance(p, (controller.Dialogue, controller.Inherited)) and all(p)), maxlen=live.history.maxlen)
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
        if row.message_id or row.kind == 'agent.notice' or (requested and row.kind in NOTICE_BODY_KINDS):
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
        return outcome('notifications', updates=[], trusted=True) if requested else ''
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
            return failure(message.error_code)
        source = message.content if message and message.generation_status == 'completed' else None
    else:
        source = await db.scalar(select(Notification.body).where(
            Notification.id == ref.id, Notification.user_id == live.user_id, Notification.session_id == ref.session_id,
            Notification.kind.in_(NOTICE_BODY_KINDS),
        ))
    if not source or len(source) > 128_000:
        return ''
    spoken = await asyncio.to_thread(controller.plain_answer, source, narration=True)
    return Reply(spoken, 'notification', ref.message_id if spoken != controller._UNSPEAKABLE else None)


async def confirm_stop(db, live, target, run):
    if not run:
        return outcome('cannot_stop', reason='automation' if await delegation.automation_active(db, target.id) else 'idle')
    if not target.title or context.clean(target.title, 160) != target.title or controller.plain_answer(target.title) != target.title:
        return outcome('stop_requires_chat')
    live.confirmation, live.confirm_until = ('stop', str(run.id)), 0
    return outcome('confirm', scope=f'Laufenden Auftrag in „{target.title}“ abbrechen')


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
                    return outcome('stopped')
        except SessionServiceError:
            pass
    return 'Der Auftrag hat sich geändert. Ich habe nichts gestoppt.'


async def enqueue(db, live, target, operation_id, text, tool):
    if text.lstrip().startswith('/') or controller.protected(text):
        return 'Ich kann das nicht per Sprache einreihen. Bitte sende es direkt im Chat.'
    await message_queue.enqueue(db, target, operation_id, {
        'content': text, '_voice': True, 'agent_profile_id': str(target.agent_profile_id),
        '_voice_context': [pair._asdict() for pair in tool._dialogue],
    })
    await db.commit()
    message_queue.schedule_delivery(target.id)
    return outcome('queued', trusted=True)


async def send(db, live, target, text, operation_id, run, tool):
    if text.lstrip().startswith('/') or controller.protected(text):
        return 'Ich kann das nicht per Sprache senden. Bitte sende es direkt im Chat.'
    label = context.clean(target.title, 80)
    if run and tool.relation in {'refine', 'replace'}:
        receipt = await service.continue_run(
            target.id, run.id, ContinueRunRequest(content=text, message_id=operation_id),
            await db.get(UserAccount, live.user_id), db, attachments=None, owned_session_query=service.get_owned_session,
            message_serializer=message_payload, voice=True,
        )
        return outcome('decision_needed' if receipt.get('requiresUi') else 'continued', chat=label)
    receipt = await service.send_message(
        target.id, SendMessageRequest(content=text, run_id=operation_id, enqueue=run is not None or tool.relation == 'queue'),
        await db.get(UserAccount, live.user_id), db, attachments=None, owned_session_query=service.get_owned_session, voice=True,
        duplicate_submission=controls.duplicate_submission, message_serializer=message_payload,
    )
    live.references = (SessionNotice(None, 'sent', label, target.id, None),)
    return outcome('queued' if receipt.get('queued') else 'started', chat=label)


def status(facts, name, spoken_title=''):
    result = {k: facts[k] for k in ('status', 'step', 'activity', 'automation') if k in facts}
    idle = result['status'] not in service.ACTIVE_RUN_STATUSES
    return outcome('status', chat=name, result=result, idle=idle, newWorkScheduled=False,
                   trusted=(not name or name == spoken_title) and result.keys() <= {'status', 'automation'})


async def read(db, live, target, ref, tool):
    facts, result, previous = await context.work(db, live, target.id, record=live.observed)
    name = context.clean(target.title, 80) if target.id != live.session_id else ''
    if tool.view == 'status' or (facts['status'] in service.ACTIVE_RUN_STATUSES and tool.view != 'previous'):
        return status(facts, name, tool.title)
    if tool.view == 'previous':
        result = previous
    elif ref.message_id or ref.kind in NOTICE_BODY_KINDS:
        result = ref.message_id  # A notice identifies one exact answer, not the newest one.
    if not result and (tool.view == 'previous' or ref.kind not in NOTICE_BODY_KINDS):
        return outcome('no_result', chat=name)
    answer = await notice_content(db, live, replace(ref, message_id=result))
    if answer and tool.view == 'summary' and answer != controller._UNSPEAKABLE:
        return Reply(answer, 'notification', result, summarize=True)
    return answer or outcome('result_requires_chat')


def _name(item: ProjectSearchResult | SessionNotice | ChatSession) -> str:
    return item.name if isinstance(item, ProjectSearchResult) else item.title


def menu_prompt(live, refs, tool, text):
    if live.question:
        return outcome('missing_chat_for_stop', selectionPending=True)
    labels = [_name(ref) or 'Ohne Titel' for ref in refs]
    if len(labels) == 1:
        labels.append('Abbrechen')
    if len(set(map(questions.phrase, labels))) != len(labels):
        labels = [f'{label}, Treffer {i}' for i, label in enumerate(labels, 1)]
    project = isinstance(refs[0], ProjectSearchResult)
    kind = 'project' if project else 'result' if isinstance(tool, controller.Read) else 'chat'
    question = QuestionItem(id='navigation', header='Auswahl', question=kind, type='single_choice',
                            allow_custom=False, options=[{'label': label} for label in labels])
    live.question = questions.Menu([question], refs, tool, text)
    return outcome('choose', kind=kind, labels=labels)


def selection(live, turn):
    menu = live.question
    q, = menu.questions
    match turn:
        case questions.Turn(action='cancel'):
            choice = None
        case questions.Turn(action='answer', question=1, custom='', options=[n]) if 1 <= n <= len(q.options):
            choice = listed(menu.choices, n)  # A single suggestion has an extra cancel option.
        case _:
            return outcome('choose', kind=q.question, labels=[o.label for o in q.options])
    live.question = None
    return (menu.tool, menu.text, choice) if choice else outcome('cancelled')


def list_outcome(refs, *, full=False, **data):
    kind = 'projects' if isinstance(refs[0], ProjectSearchResult) else 'sessions'
    if len(refs) > 3 and not full:
        return outcome('offer_list', kind=kind, count=len(refs), exact=True, **data)
    return outcome('list', kind=kind, count=len(refs), labels=[_name(ref) or 'Ohne Titel' for ref in refs], exact=full, **data)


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
        return list_outcome(live.references, full=True)
    if live.projects and not live.references:
        rows = await db.execute(select(Project.id, Project.name).where(
            Project.user_id == live.user_id, Project.id.in_([p.id for p in live.projects]),
            Project.archived_at.is_(None), Project.delete_at.is_(None),
        ))
        if dict(rows.all()) == {p.id: p.name for p in live.projects}:
            return list_outcome(live.projects, full=True)
    return outcome('list_unavailable')


def similar(query, candidates):
    names = {n.casefold(): n for n in map(_name, candidates) if n and context.clean(n, 240) == n}
    matches = get_close_matches(query.casefold(), names, n=3, cutoff=.75)
    return [item for key in matches for item in candidates if _name(item) == names[key]]


def listed(refs, number, name=''):
    """Use the spoken list, not a fresh search or a newly sorted result."""
    if number is not None:
        return refs[number - 1] if not name and 1 <= number <= len(refs) else None
    matches = [ref for ref in refs if name and _name(ref).casefold() == name.casefold()]
    return matches[0] if len(matches) == 1 else None


async def found_chat(db, live, ref):
    from mato_loop_backend.voice.service import owned_chat

    target = await owned_chat(db, ref.session_id, live.user_id)
    if (target.title != ref.title or controller.plain_answer(ref.title) != ref.title
            or (len(live.projects) == 1 and live.projects[0].id != target.project_id)):
        live.references = ()
        return outcome('verify_title_in_chat')
    if target.id == live.session_id:
        return outcome('already_open', chat=ref.title)
    # This is an offer, not an instruction to the conversation model to open a chat.
    live.confirmation, live.confirm_until = ('open', str(target.id)), 0
    return outcome('confirm', scope=f'Session „{ref.title}“ öffnen')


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
        return outcome('ambiguous_project', name=name, requiresUi=True)
    creating = isinstance(tool, controller.Switch) and tool.create
    if not exact and (name or creating) and not live.question:
        if name and not rows:
            candidates = await GlobalSearchService.projects(db, owner_id=live.user_id, query='', limit=100, active_only=True)
            rows = similar(name, candidates)
        choices = tuple(p for p in (rows[:3] if name else rows) if len(p.name) <= 180)
        if choices:
            await live.trace_lookup_result('projects', suggestions=[p.name for p in choices])
            return menu_prompt(live, choices, tool, text)
        if rows:
            return outcome('need_project_name')
    live.projects = exact if name else rows
    await live.trace_lookup_result('projects', matches=[{'name': p.name, 'chats': p.session_count} for p in live.projects])
    if not live.projects:
        return outcome('no_project_match')
    if len(live.projects) > 1:
        return list_outcome(live.projects)
    project, = live.projects
    if isinstance(tool, controller.Sessions) and tool.view == 'projects':
        return outcome('project', project=project.name, chats=project.session_count)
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
        return outcome('create_requires_ui')
    if len(set(tool.turns)) != len(tool._dialogue) or (tool._dialogue and not tool.start_work):
        return 'Ich konnte die ausgewählten Gesprächsteile nicht zuordnen. Der Chat wurde nicht angelegt.'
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
        return outcome('create_requires_ui')
    live.confirmation, live.confirm_until = ('create', request), 0
    destination = f'im Projekt „{request.project_name}“' if request.project_id else 'ohne Projekt'
    scope = f'Neuen Chat {destination} mit Profil „{request.profile_name}“ anlegen und öffnen'
    if request.dialogue:
        scope += ', ausgewählte Teile des Gesprächs dorthin übertragen'
    if request.text:
        scope += ' und den gesprochenen Auftrag starten'
    return outcome('confirm', scope=scope)


async def create_chat(coordinator, db, live, request: CreateRequest, operation_id):
    if not isinstance(request, CreateRequest) or live.session_id != request.source_id:
        return outcome('not_confirmed')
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
    if not request.text:
        return outcome('created', project=request.project_name)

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
        receipt = {}
    if receipt.get('error') or not receipt.get('runId') or receipt.get('requiresUi'):
        return outcome('created', project=request.project_name, workStarted=False)
    live.turn.request = context.clean(request.text, 350)
    live.bind_request(UUID(receipt['runId']), live.turn, controller.Send(target='current'))
    live.remember((request.text, ''))
    return outcome('created', project=request.project_name, workStarted=True)


def _work_binding(chat):
    return message_queue.handoff_binding(chat), message_queue.workspace_binding(chat), chat.trust_level, chat.workspace_mode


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
        items = similar(title, candidates)[:10]
    kind = 'listed' if listing and not recent else 'addressed'
    refs = tuple(SessionNotice(None, kind, context.clean(item.title, 80), item.id, None) for item in items)
    # Reverse substring and similarity hits are suggestions, never authorized destinations.
    suggestion = bool(title and refs and title.casefold() not in items[0].title.casefold())
    await live.trace_lookup_result('sessions', matches=[r.title for r in refs], suggestion=suggestion)
    if listing:
        live.references = refs
    if not refs:
        return outcome('no_chat_match', project=project.name if project else '', askForName=not listing)
    if not listing:
        return refs[0] if title and not suggestion and len(refs) == 1 else menu_prompt(live, refs, tool, text)
    if recent:
        live.discussed = refs[0]
        facts, _, _ = await context.work(db, live, refs[0].session_id, record=live.observed)
        return status(facts, refs[0].title)
    exact = title and questions.phrase(items[0].title) == questions.phrase(title)
    if exact and len(refs) == 1:
        return await found_chat(db, live, refs[0])
    return list_outcome(refs, project=project.name if project else '', similarOnly=bool(title and not exact))


async def destination(db, live, tool, text, *, selected: SessionNotice | ProjectSearchResult | None = None) -> SessionNotice | str:
    switching = isinstance(tool, controller.Switch)
    create = switching and tool.create
    if create and tool.standalone:
        if selected or tool.project or tool.project_number or tool.number:
            return 'Ein einzelner Chat kann keinem Projekt zugeordnet werden. Ich habe nichts angelegt.'
        live.projects = live.references = ()
        return await confirm_create(db, live, tool, text)
    if isinstance(selected, SessionNotice):
        return selected
    view = tool.view if isinstance(tool, controller.Sessions) else None
    target = getattr(tool, 'target', None)
    title = tool.title
    if target == 'discussed' and not (selected or create or title or tool.project):
        return live.discussed or outcome('need_chat_name')
    if view == 'current':
        chat = await db.get(ChatSession, live.session_id)
        return outcome('current_chat', chat=context.clean(chat.title, 80) or 'Ohne Titel')
    if view == 'listed':
        return await listed_reply(db, live)
    if view == 'work':
        rows = await controls.work_rows(db, live.user_id, ChatSession.parent_session_id.is_(None), limit=10)
        return outcome('work' if rows else 'no_active_or_recent_tasks', lastHours=24, trusted=not rows,
                       tasks=[{'chat': context.clean(row.title, 120), 'status': row.status} for row in rows])

    number = getattr(tool, 'project_number', None)
    project = selected or listed(live.projects, number, tool.project)
    if number and not project:
        return outcome('need_project_name')
    if ((switching or (view == 'sessions' and title)) and not (create or project or tool.project)
            and live.references and live.references[0].kind == 'listed'):
        if chat := listed(live.references, getattr(tool, 'number', None), title):
            if switching:
                return chat
            await live.trace_lookup_result('sessions', matches=[chat.title], retained=True)
            return await found_chat(db, live, chat)
        if title and len(live.projects) == 1:
            project, = live.projects
    if switching and tool.number:
        return outcome('need_chat_name')
    if project or tool.project or view == 'projects' or create:
        project = await project_target(db, live, tool, text, project)
        if isinstance(project, str):
            return project
    elif view or title or (switching and target == 'current'):
        live.projects = ()
    elif target == 'current':
        return SessionNotice(None, 'current', '', live.session_id, None)
    elif not live.references:
        return outcome('need_chat_name')
    else:
        return live.references[0] if len(live.references) == 1 else menu_prompt(live, live.references, tool, text)
    return await chat_target(db, live, tool, text, project, title)

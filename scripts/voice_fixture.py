"""Synthetic, single-process voice evaluation. Close the call before leaving fixture()."""

from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import delete, select

from mato_loop_backend.config import PROJECT_ROOT, get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.files import storage
from mato_loop_backend.models import AgentRun, ChatSession, Message, Project, UserAccount
from mato_loop_backend.sessions import message_queue, service
from mato_loop_backend.settings import SettingsStore, load_effective_ai
from mato_loop_backend.settings.models import (
    AgentIdentitySettings,
    AgentProfilesSettings,
    IntegrationSettings,
)
from mato_loop_backend.settings.session_profiles import SessionTemplatesSettings
from mato_loop_backend.voice import context, delegation, internal, preferences
from mato_loop_backend.voice.service import VoiceCoordinator


@dataclass(frozen=True)
class VoiceFixture:
    user_id: UUID
    session_id: UUID
    targets: dict[str, UUID]
    dispatches: list[dict] = field(default_factory=list)


# Project index, title, last request and final answer, newest first. Two projects
# deliberately share a name; chat titles remain unambiguous in the result map.
_PROJECTS = ("MatoLoop", "Urlaub", "Garten", "Werkstatt", "Werkstatt")
_CHATS = (
    (
        None,
        "Sprachtest",
        "Wie ziehe ich Sonnenblumen auf dem Balkon?",
        "Für Sonnenblumen auf dem Balkon eignen sich niedrige Sorten. Wähle einen sonnigen Platz und einen "
        "großen Topf mit Wasserabzug. Säe die Kerne zwei Zentimeter tief und halte die Erde leicht feucht.",
    ),
    (
        0,
        "Sprachsteuerung",
        "Was fehlt noch beim Sprachtest?",
        "Der Wechsel zwischen Chats klappt. Als Nächstes testen wir das Unterbrechen beim Vorlesen.",
    ),
    (
        0,
        "Dashboard",
        "Wie sieht der Entwurf für die Startseite aus?",
        "Oben stehen offene Aufgaben. Darunter folgen die zuletzt aktiven Projekte mit ihrem Status.",
    ),
    (
        0,
        "Benachrichtigungen",
        "Was ist bei der mobilen Ansicht noch offen?",
        "Die Abstände passen jetzt. Die Anzeige langer Projektnamen auf kleinen Bildschirmen ist noch offen.",
    ),
    (2, "Pflanzplan", "Wann säe ich Radieschen?", "Die erste Aussaat ist je nach Sorte ab März möglich."),
    (3, "Regalplanung", "Wie breit ist das neue Regal?", "Für das Holzregal sind achtzig Zentimeter vorgesehen."),
    (4, "Regalplanung Keller", "Was fehlt für das Kellerregal?", "Auf der Liste stehen noch vier Winkel."),
)


async def _completed(db, chat, request, answer, at, run_id):
    # Voice orientation and readback use the run's actual result, not a loose assistant message.
    start = at - timedelta(seconds=2)
    question = Message(session_id=chat.id, role="user", content=request, created_at=start)
    result = Message(session_id=chat.id, role="assistant", content=answer, created_at=at)
    db.add_all([question, result])
    await db.flush()
    run = AgentRun(
        id=run_id,
        session_id=chat.id,
        agent_profile_id=chat.agent_profile_id,
        status="completed",
        input_message_id=question.id,
        result_message_id=result.id,
        created_at=start,
        completed_at=at,
    )
    db.add(run)
    await db.flush()
    return run


async def _seed(db, owner):
    active = await db.scalars(select(UserAccount.is_admin).where(UserAccount.is_active).limit(2))
    if active.all() != [True]:
        raise RuntimeError("Voice evaluation requires an isolated dev instance with one active administrator")
    db.add(owner)
    await db.flush()
    now = datetime.now(UTC)
    projects = [
        Project(user_id=owner.id, name=name, updated_at=now - timedelta(minutes=i))
        for i, name in enumerate(_PROJECTS)
    ]
    db.add_all(projects)
    await db.flush()
    targets = {}
    for i, (project, title, request, answer) in enumerate(_CHATS):
        at = now - timedelta(minutes=2 + i * 19)
        chat = ChatSession(
            user_id=owner.id,
            project_id=projects[project].id if project is not None else None,
            title=title,
            title_generation_status="completed",
            trust_level="public",
            memory_mode="disabled",
            web_search_policy="disabled",
            created_at=at - timedelta(minutes=1),
            updated_at=at,
            last_read_at=at,
        )
        db.add(chat)
        await db.flush()
        await _completed(db, chat, request, answer, at, uuid4())
        targets[title] = chat.id
    return VoiceFixture(owner.id, targets["Sprachtest"], targets)


def _isolate(stack, data):
    # Start, switch and confirmed creation provision storage even for an empty chat.
    directory = stack.enter_context(TemporaryDirectory(prefix="voice-eval-"))
    config = get_runtime_config().model_copy(update={"data_dir": Path(directory)})
    stack.enter_context(patch.object(storage, "get_runtime_config", lambda: config))

    load = SettingsStore.load_optional

    async def scoped_settings(session, settings_type, *, user_id=None, for_update=False):
        if user_id is not None and user_id != data.user_id:
            raise RuntimeError("Unexpected settings owner in voice evaluation")
        # Use shipped names and templates, never instance personas or integration profiles.
        if settings_type in (
            AgentIdentitySettings,
            AgentProfilesSettings,
            IntegrationSettings,
            SessionTemplatesSettings,
        ):
            return None
        return await load(session, settings_type, user_id=user_id, for_update=for_update)

    async def labels(db, user_id):
        # Keep the actual global inventory and provider selection. Only alias display
        # labels in orientation, ASR vocabulary and spoken preference menus.
        ai = await load_effective_ai(db, user_id)
        for i, model in enumerate(ai.models, 1):
            model.name = f"Testmodell {i}"
        return ai

    stack.enter_context(patch.object(SettingsStore, "load_optional", staticmethod(scoped_settings)))
    for module in (context, internal, preferences):
        stack.enter_context(patch.object(module, "load_effective_ai", labels))

    reconcile = delegation.reconcile

    async def scoped_reconcile(db, *, user_id=None, **options):
        if user_id is not None and user_id != data.user_id:
            raise RuntimeError("Unexpected voice delegation owner")
        await reconcile(db, user_id=data.user_id, **options)

    async def blocked(*args, **kwargs):
        raise RuntimeError("Live work and instance recovery are disabled during voice evaluation")

    continue_run = service.continue_run

    async def conversation_only(session_id, run_id, payload, user, db, **options):
        if user.id != data.user_id or not options.get('voice') or not await db.scalar(select(AgentRun.id).join(
            ChatSession, ChatSession.id == AgentRun.session_id,
        ).where(ChatSession.id == session_id, ChatSession.user_id == data.user_id,
                ChatSession.session_type == 'ephemeral', AgentRun.id == run_id)):
            return await blocked()
        return await continue_run(session_id, run_id, payload, user, db, **options)

    stack.enter_context(patch.object(VoiceCoordinator, "recover", blocked))
    stack.enter_context(patch.object(delegation, "reconcile", scoped_reconcile))
    stack.enter_context(patch.object(service.AgentRuntime, "start", blocked))
    stack.enter_context(patch.object(service.AgentRuntime, "cancel_and_wait", blocked))
    stack.enter_context(patch.object(service, "continue_run", conversation_only))


def _spy(stack, data, answer):
    async def admit(db, session_id, text, run_id, kind, dialogue=None):
        chat = await db.scalar(
            select(ChatSession).where(
                ChatSession.id == session_id,
                ChatSession.user_id == data.user_id,
            )
        )
        if not chat:
            raise RuntimeError("Unexpected voice dispatch destination")
        entry = {"sessionId": str(session_id), "kind": kind, "text": text, "voiceContext": dialogue or []}
        if kind == "queue":
            data.dispatches.append(entry)
            return None  # Never persist a queue entry that another process could deliver.
        run = await _completed(db, chat, text, answer, datetime.now(UTC), run_id)
        await db.commit()
        data.dispatches.append({**entry, "runId": str(run.id)})
        return run

    async def start(db, item, content, profile_id, *, run_id, voice_connection_id, voice_context=None):
        return await admit(db, item.id, content, run_id, "start", voice_context)

    async def send(session_id, payload, user, db, **kwargs):
        kind = "queue" if payload.enqueue else "send"
        await admit(db, session_id, payload.content, payload.run_id, kind)
        return {"queued": payload.enqueue}

    async def enqueue(db, session, request_id, payload):
        await admit(db, session.id, payload["content"], request_id, "queue", payload.get("_voice_context"))

    stack.enter_context(patch.object(service, "start_message", start))
    stack.enter_context(patch.object(service, "send_message", send))
    stack.enter_context(patch.object(message_queue, "enqueue", enqueue))
    stack.enter_context(patch.object(message_queue, "schedule_delivery", lambda session_id: None))


@asynccontextmanager
async def fixture(answer: str) -> AsyncIterator[VoiceFixture]:
    """Use serially in the dev backend's standalone evaluator, never in the ASGI process."""
    url = engine.url
    if (
        get_runtime_config().environment != "dev"
        or PROJECT_ROOT != Path("/workspace")
        or url.host != "db"
        or url.port not in (None, 5432)
        or url.query
    ):
        raise RuntimeError("Voice evaluation requires the worktree-local dev Compose database")
    owner = UserAccount(id=uuid4(), username=f"voice-eval-{uuid4().hex}", is_active=True, is_admin=False)
    async with AsyncSessionFactory.begin() as db:
        data = await _seed(db, owner)
    try:
        with ExitStack() as stack:
            _isolate(stack, data)
            _spy(stack, data, answer)
            yield data
    finally:
        async with AsyncSessionFactory.begin() as db:
            # Chats cascade to messages, runs, connections and operations. Delete
            # them first for the composite project FK; projects and delegations
            # cascade from this one account, including chats created during a call.
            await db.execute(delete(ChatSession).where(ChatSession.user_id == data.user_id))
            await db.execute(delete(UserAccount).where(UserAccount.id == data.user_id))

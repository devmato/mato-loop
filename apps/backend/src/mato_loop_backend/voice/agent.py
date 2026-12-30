"""Connection-owned, interactive agent runs. No work scheduler or work tool registry."""

import asyncio
from uuid import uuid4

from sqlalchemy import delete, select

from mato_loop_backend.agent.run_support import _snapshot_tool_call_limit
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.models import AgentRun, ChatSession, Message, UserAccount, VoiceOperation
from mato_loop_backend.providers.usage import UsageContext
from mato_loop_backend.sessions import service
from mato_loop_backend.sessions.contracts import ContinueRunRequest
from mato_loop_backend.settings import effective_model_pseudonymization, effective_model_trust
from mato_loop_backend.voice import controller, delegation, steering


class VoiceRun:
    def __init__(self, coordinator, live, turn, text, wav, snapshot, operation_id, apply, target):
        self.coordinator, self.live = coordinator, live
        self.session_id, self.run_id = live.internal.session_id, uuid4()
        self.work_id = live.session_id
        self.turn, self.text, self.wav = turn, text, wav
        self.operation_id, self.apply = operation_id, apply
        self.snapshot = snapshot
        self.schemas = controller.tool_specs(controller.VOICE_TOOLS)
        self.provider = target['provider']
        self.model, self.effort = controller.speech_model(target['model'], self.provider, live.reasoning_effort)
        self.usage = UsageContext(live.user_id, 'voice_controller', self.work_id)
        self.pending = {}
        self.reply = None

    async def start(self, factory, profile_id):
        trust = effective_model_trust(self.provider, self.model).value
        run = AgentRun(id=self.run_id, session_id=self.session_id, status='running', agent_profile_id=profile_id,
                       model_config_id=self.model.id, model_name=self.model.name or self.model.model_id, trust_level=trust,
                       pseudonymization_enabled=self.live.pseudonymize or effective_model_pseudonymization(self.provider, self.model))
        message = Message(id=self.turn.id, session_id=self.session_id, role='user', content=self.text, trust_level=trust)
        _snapshot_tool_call_limit(message, run.id, 6)
        async with factory() as db:
            session = await db.get(ChatSession, self.session_id, with_for_update=True)
            if session is None:
                db.add(ChatSession(id=self.session_id, user_id=self.live.user_id, title='Voice', session_type='ephemeral',
                                   title_generation_status='skipped', memory_mode='disabled', web_search_policy='disabled',
                                   trust_level=trust, agent_profile_id=profile_id))
                await db.flush()
            elif session.session_type != 'ephemeral' or session.user_id != self.live.user_id:
                raise service.SessionServiceError(409, 'voice.notActive')
            else:
                # Only the active input needs a durable continuation anchor. Earlier
                # dialogue is bounded and replayed from the connection's playback ledger.
                await db.execute(delete(AgentRun).where(AgentRun.session_id == self.session_id))
                await db.execute(delete(Message).where(Message.session_id == self.session_id))
            db.add_all([run, message])
            await db.flush()
            run.input_message_id = message.id
            await db.commit()
            self.live.internal.agent = self
            try:
                async with asyncio.timeout_at(self.snapshot.deadline) as self.timeout:
                    await AgentRuntime.run_voice(db, run, self)
                run.status = 'completed'
                await db.commit()
                return self.reply
            except BaseException:
                await AgentRuntime.purge_ephemeral(db, self.live.user_id, self.session_id)
                raise
            finally:
                self.live.internal.agent = None

    async def direct(self, db, turn, text, wav):
        """Admit only a fresh PCM utterance to this connection's own active run."""
        live = self.live
        if (not text or text.startswith('/') or len(text) > 16000 or not controller.safe_pair((text, ''))
                or turn.started_at < live.consent_at or self.snapshot.exchanges or self.pending
                or live.question or live.confirmation or live.active_voice_approval or live.repeat_approval
                or live.session_id != self.work_id or live.internal.agent is not self):
            return False
        record = await self.coordinator.validate(db, live)
        if record.status != 'active':
            return False

        async def owned(conn, session_id, user_id, *, for_update):
            if (session_id, user_id) != (self.session_id, live.user_id) or live.internal.agent is not self:
                return None
            return await conn.scalar(select(ChatSession).where(
                ChatSession.id == session_id, ChatSession.user_id == user_id, ChatSession.session_type == 'ephemeral',
            ).with_for_update())

        self.pending[turn.id] = (turn, wav)
        try:
            user = await db.get(UserAccount, live.user_id)
            db.add(VoiceOperation(id=turn.id, connection_id=live.id, provider_call_id=str(turn.id), name='turn', result={}))
            receipt = await service.continue_run(
                self.session_id, self.run_id, ContinueRunRequest(content=text, message_id=turn.id), user,
                db, attachments=None, owned_session_query=owned, message_serializer=lambda row: row.id, voice=True,
            )
            return not receipt.get('requiresUi')
        except service.SessionServiceError as exc:
            if exc.code not in {'session.runInactive', 'session.notFound'}:
                raise
            return False

    async def prepare(self, db, message):
        live = self.live
        if live.session_id != self.work_id or (await self.coordinator.validate(db, live)).status != 'active':
            raise service.SessionServiceError(409, 'voice.notActive')
        if message.id == self.turn.id:
            return
        # A committed direct message supersedes the generation, not a work run.
        turn, self.wav = self.pending.pop(message.id)
        live.remember(controller.Dialogue(self.text))
        self.turn, self.text, self.operation_id = turn, message.content, message.id
        session = await db.get(ChatSession, self.work_id)
        self.snapshot = await steering.orientation(db, session, await delegation.current_run(db, self.work_id),
                                                   live, self.text, turn=turn)
        self.timeout.reschedule(self.snapshot.deadline)

    async def dispatch(self, result):
        tool = self.snapshot.proposal(result, self.text)
        # A model deadline must never cancel an admitted action halfway through.
        self.timeout.reschedule(None)
        self.reply = await self.apply(tool, self.turn, self.text, self.snapshot, self.operation_id)
        if self.reply is None:
            self.timeout.reschedule(self.snapshot.deadline)
        return self.reply is None

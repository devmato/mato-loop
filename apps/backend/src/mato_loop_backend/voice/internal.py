from __future__ import annotations

import asyncio
import io
import logging
import struct
import time
import wave
from collections import deque
from collections.abc import Callable
from contextlib import aclosing
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import webrtcvad

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import ChatSession
from mato_loop_backend.privacy import PseudonymizationError
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.media import (
    _protected_text,
    resolve_voice_media,
    stream_voice_pcm,
    transcribe_voice_turn,
)
from mato_loop_backend.providers.realtime.settings import InternalTarget
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import (
    SettingsStore,
    UserProfileSettings,
    load_effective_ai,
)
from mato_loop_backend.settings.language import preferred_language
from mato_loop_backend.voice import (
    context,
    controller,
    questions,
    steering,
)

if TYPE_CHECKING:
    from fastapi import WebSocket

    from mato_loop_backend.voice.approvals import SpokenApproval
    from mato_loop_backend.voice.service import LiveConnection, SpeechTurn, VoiceCoordinator

logger = logging.getLogger(__name__)
MIC_FRAME_BYTES = 640  # 20 ms of 16 kHz mono PCM16 LE.
MAX_TURN_FRAMES = 1_000
_QUIET_FRAMES = 30
_PCM_BYTES_PER_SECOND = 48_000
_VAD_MODE = 3
_Frame = tuple[bytes, bool, int]  # PCM, speech above the level floor, mean square


def _wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(pcm)
    return out.getvalue()


class InternalVoice:
    """Audio transport for ordinary chat runs."""

    def __init__(
        self, coordinator: VoiceCoordinator, live: LiveConnection,
        asr: InternalTarget, tts: InternalTarget, voice: str,
    ) -> None:
        self.coordinator = coordinator
        self.live = live
        self.asr, self.tts = asr, tts
        self.voice = voice
        self.socket: WebSocket | None = None
        self._send_lock = asyncio.Lock()
        self._preroll: deque[_Frame] = deque(maxlen=15)
        self._frames: list[_Frame] = []
        self._started_during_playback = False
        self._quiet = 0
        self._vad = webrtcvad.Vad(_VAD_MODE)
        self._background = 0.0
        self._last_frame = 0.0
        self._response: asyncio.Task[None] | None = None
        self._segments = deque()
        self._playback_id: str | None = None
        self._drained: asyncio.Event | None = None
        self._last_question = ""

    async def attach(self, socket: WebSocket) -> None:
        async with AsyncSessionFactory() as db:
            record = await self.coordinator.validate(db, self.live, lock=True)
            record.status = "active"
            await db.commit()
        self.socket = socket
        self.coordinator.ready(self.live)

    async def send(self, payload: dict | bytes) -> None:
        async with self._send_lock, asyncio.timeout(5):
            if self.socket is None:
                raise SessionServiceError(409, "voice.connectionLost")
            if isinstance(payload, bytes):
                await self.socket.send_bytes(payload)
            else:
                await self.socket.send_json(payload)

    async def frame(self, pcm: bytes) -> None:
        if len(pcm) != MIC_FRAME_BYTES:
            raise SessionServiceError(422, "validation.invalid")
        now = asyncio.get_running_loop().time()
        if self._frames and now - self._last_frame > 1:
            self._submit()
        if now - self._last_frame > 1:
            if self._last_frame:
                self._vad = webrtcvad.Vad(_VAD_MODE)
                self._background = 0.0
            self._preroll.clear()
        self._last_frame = now
        # WebRTC labels a short tail after speech as voiced. Don't count quiet tail
        # frames toward an interruption or let them delay the end of a reply.
        playing = self.live.audio_buffer_pending
        power = sum(x * x for (x,) in struct.iter_unpack("<h", pcm)) // 320
        voiced = self._vad.is_speech(pcm, 16_000)
        # Estimate ambient power only from non-speech outside playback. Require
        # contrast at onset, not throughout soft syllables or short answers.
        if not voiced and not playing and not self._frames:
            self._background += (min(power, 350 ** 2) - self._background) / 20
        speech = voiced and power >= 200 ** 2
        frame = (pcm, speech, power)
        if not self._frames:
            self._preroll.append(frame)
            if not speech or power < 2 * self._background:
                return
            # Count soft consonants too, but require a louder core to interrupt playback.
            window, required = (13, 8) if playing else (10, 6)
            levels = [p for _, voiced, p in list(self._preroll)[-window:] if voiced]
            if len(levels) < required or (playing and sum(p >= 500 ** 2 for p in levels) < 5):
                return
            self._started_during_playback = playing
            # VAD does not establish address, even during private prompts.
            self.live.user_speaking = True
            self._frames = list(self._preroll)
            self._preroll.clear()
            return
        self._frames.append(frame)
        self._quiet = 0 if speech else self._quiet + 1
        if self._quiet >= _QUIET_FRAMES or len(self._frames) >= MAX_TURN_FRAMES:
            self._submit()

    def flush_when_idle(self) -> None:
        if self._frames and asyncio.get_running_loop().time() - self._last_frame >= 0.65:
            self._submit()

    def _submit(self) -> None:
        frames, self._frames = self._frames, []
        # Count pauses between speech frames, not the pre-roll or end-of-turn silence.
        voiced = [i for i, (_, speech, _) in enumerate(frames) if speech]
        span = voiced[-1] - voiced[0] + 1
        reason = "accepted"
        if len(voiced) < 8:
            reason = "too_short"
        elif len(voiced) < 25 and len(voiced) * 2 < span:
            reason = "sparse_speech"
        self._quiet = 0
        self.live.user_speaking = False
        from mato_loop_backend.voice.service import SpeechTurn

        stopped = time.monotonic()
        turn = SpeechTurn(started_at=stopped - (len(frames) - voiced[0]) * .02, stopped_at=stopped)
        self.live.diagnostic(
            "voice.speech_stopped", turnId=str(turn.id), durationMs=len(frames) * 20,
            speechMs=len(voiced) * 20, speechRatio=round(len(voiced) / span, 3),
            peakFrameRms=round(max(power for _, _, power in frames) ** .5),
            duringPlayback=self._started_during_playback, reason=reason,
        )
        if reason != "accepted":
            self.live.result_wakeup.set()
            return
        if len(self._segments) >= 16:
            raise SessionServiceError(502, 'voice.protocolError')
        self._segments.append((turn, b''.join(chunk for chunk, _, _ in frames)))
        if not self.live.playback:
            self.live.phase = 'thinking'
        self.coordinator._start_input(self.live)

    async def listen(self):
        live = self.live
        while self._segments:
            turn, pcm = self._segments.popleft()
            # Only combine adjacent fragments separated by a brief pause, never decisions.
            while self._segments and not (live.active_voice_approval or live.repeat_approval or live.confirmation or live.question):
                following, more = self._segments[0]
                gap = following.stopped_at - turn.stopped_at - len(more) / 32_000
                if gap > .35 or len(pcm) + len(more) > MAX_TURN_FRAMES * MIC_FRAME_BYTES:
                    break
                self._segments.popleft()
                turn = following
                pcm += more
            await self._transcribe(pcm, turn)

    def playback_done(self, playback_id: str) -> None:
        if playback_id == self._playback_id and self._drained is not None:
            self._drained.set()

    def reset_input(self) -> None:
        self._segments.clear()
        worker = self.live.input_worker
        if worker and worker is not asyncio.current_task():
            worker.cancel()
        self._last_question = ""
        self._frames.clear()
        self._preroll.clear()
        self._quiet = 0
        self.live.user_speaking = False
        self._vad = webrtcvad.Vad(_VAD_MODE)
        self._background = 0.0

    async def interrupt(self) -> None:
        response = self._response
        if response is None or response.done() or response is asyncio.current_task():
            return
        response.cancel()
        await self.send({"audio": "clear"})
        await asyncio.gather(response, return_exceptions=True)
        # A task cancelled before its first step never enters _answer's finally block.
        if response is self._response and self.live.response_active:
            self._finish(self.live.playback)

    async def close(self) -> None:
        self.reset_input()
        response = self._response
        if response is not None and response is not asyncio.current_task():
            response.cancel()
            await asyncio.gather(response, return_exceptions=True)
        self.socket = None
        self._frames.clear()
        self._preroll.clear()

    def announce(self, text: str, *, approval: SpokenApproval | None = None, origin: str = "task_result",
                 run_id: UUID | None = None, on_segment: Callable[[str], None] | None = None) -> None:
        self._last_question = ""
        self.live.phase = "thinking"
        self.live.response_active = True
        self.live.begin_playback(origin, run_id, approval, text=text)
        self._response = asyncio.create_task(self._answer(text, approval, origin, on_segment))

    async def _transcribe(self, pcm: bytes, turn: SpeechTurn) -> None:
        live = self.live
        prompt = None
        wav = _wav(pcm)
        async with AsyncSessionFactory() as db:
            await self.coordinator.validate(db, live)
            asr = await resolve_voice_media(db, *self.asr)
            language = await preferred_language(db, live.user_id)
            if (asr.provider.adapter_type == 'lemonade' and 'whisper' in asr.model.model_id.lower()
                    and not (live.active_voice_approval or live.repeat_approval or live.confirmation)):
                if live.question:
                    current = questions.active(live).questions[getattr(live.question, "current_index", 0)]
                    prompt = ', '.join(filter(None, (context.clean(o.label, 48) for o in current.options)))[:300] or None
                else:
                    session = await db.get(ChatSession, live.session_id)
                    profile = await SettingsStore.load(db, UserProfileSettings, user_id=live.user_id)
                    vocabulary = await context.vocabulary(db, session, profile, await load_effective_ai(db, live.user_id))
                    prompt = '\n'.join(filter(None, (self._last_question, vocabulary))) or None
        text = await transcribe_voice_turn(
            asr, wav, language=language, prompt=prompt, force_pseudonymization=live.pseudonymize,
        )
        live.diagnostic('voice.transcribed', turnId=str(turn.id), speechStoppedToTranscriptMs=turn.elapsed())
        await self.coordinator.accept_transcript(live, str(turn.id), text, wav=wav, turn=turn)
        if live.turn is turn:
            self._last_question = ''

    async def _answer(
        self, text: str, approval: SpokenApproval | None = None,
        origin: str = "task_result", on_segment: Callable[[str], None] | None = None,
    ) -> None:
        live = self.live
        playback = live.playback
        try:
            async with AsyncSessionFactory() as db:
                await self.coordinator.validate(db, live)
                tts = await resolve_voice_media(db, *self.tts)
                if playback and (reading := playback.reading) and reading.summarize:
                    target = await steering.conversation_target(db, live)
                    await db.commit()
                    try:
                        if target and reading.update_prompt:
                            target['instructions'] = reading.update_prompt
                        summary = await controller.summarize(db, text=text, **target) if target else ''
                    except ProviderError:
                        summary = ''
                    if live.user_speaking:
                        return  # Keep the original reading until there is room to speak.
                    if not summary and reading.update_prompt == controller.OPTIONAL_UPDATE:
                        live.reading = None
                        return
                    text = summary or 'Die Zusammenfassung ist nicht verfügbar. Die Details stehen im Chat.'
                    reading.summarize = False
                    playback.text = reading.parts[0] = reading.text = text
                    if not summary or summary == controller._UNSPEAKABLE:
                        reading.message_id = reading.progress = None
                choice = origin == 'confirmation'
                if (approval is not None or choice) and await _protected_text(
                    tts.provider, tts.model, text, force=live.pseudonymize,
                ) != text:
                    if choice:
                        live.confirmation = None
                        text = 'Bitte prüfe die Aktion im Chat.'
                    else:
                        text, approval = "Bitte prüfe die Freigabe im Chat.", None
            loop = asyncio.get_running_loop()
            playback_end = loop.time()
            async with aclosing(stream_voice_pcm(
                tts, text, self.voice, force_pseudonymization=live.pseudonymize,
                on_segment=on_segment,
            )) as chunks:
                async for chunk in chunks:
                    if playback and not playback.started:
                        live.audio_started(playback)
                        if playback.trace_id and live.debug:
                            await self.send({'type': 'playback.trace', 'playbackId': playback.trace_id})
                    for offset in range(0, len(chunk), 4_800):
                        frame = chunk[offset:offset + 4_800]
                        # Bound the amount scheduled ahead of playback so clearing stays responsive.
                        await asyncio.sleep(max(0, playback_end - loop.time() - 0.35))
                        await self.send(frame)
                        playback_end = max(playback_end, loop.time()) + len(frame) / _PCM_BYTES_PER_SECOND
            self._drained = asyncio.Event()
            self._playback_id = playback.trace_id if playback and playback.trace_id else uuid4().hex
            await self.send({"audio": "done", "playbackId": self._playback_id})
            async with asyncio.timeout(max(0, playback_end - loop.time()) + 5):
                await self._drained.wait()
            if playback:
                playback.drained = True
            if approval is None and len(text) <= 200 and text.rstrip().endswith("?"):
                self._last_question = text.strip()
            if (approval is not None or origin == 'confirmation') and live.audio_buffer_pending:
                # Speech may have started before VAD has enough frames to start a turn.
                if self._frames or any(s for _, s, _ in self._preroll):
                    live.replay_prompt()
                    return
                self._preroll.clear()
                live.prompt_played(origin, approval)
        except (SessionServiceError, AgentRunError, ProviderError, PseudonymizationError) as exc:
            code = exc.public_code if isinstance(exc, ProviderError) else str(exc) if isinstance(exc, PseudonymizationError) else exc.code
            await self.coordinator.stop(live.id, error_code=code)
        except Exception as exc:
            logger.warning("Internal voice turn failed: exception=%s", type(exc).__name__)
            await self.coordinator.stop(live.id, error_code="voice.connectionLost")
        finally:
            self._finish(playback)

    def _finish(self, playback) -> None:
        live = self.live
        if playback:
            playback.interrupted = not playback.drained
            live.end_playback()
        self._playback_id = self._drained = None
        live.response_active = live.audio_buffer_pending = False
        if live.phase not in {"closing", "ended"}:
            live.phase = "listening"
            live.result_wakeup.set()

from __future__ import annotations

import asyncio
import io
import logging
import struct
import wave
from collections import deque
from contextlib import aclosing
from typing import TYPE_CHECKING
from uuid import uuid4

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.privacy import PseudonymizationError
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.media import (
    resolve_voice_media,
    stream_voice_pcm,
    transcribe_voice_turn,
)
from mato_loop_backend.providers.realtime.settings import InternalTarget
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.settings import effective_model_pseudonymization

if TYPE_CHECKING:
    from fastapi import WebSocket

    from mato_loop_backend.voice.service import LiveConnection, VoiceCoordinator

logger = logging.getLogger(__name__)
MIC_FRAME_BYTES = 640  # 20 ms of 16 kHz mono PCM16 LE.
MAX_TURN_FRAMES = 1_000
_QUIET_FRAMES = 30
_PCM_BYTES_PER_SECOND = 48_000


def _wav(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(pcm)
    return out.getvalue()


class InternalVoice:
    """One direct voice dialogue using the same lease and transcript sink as Realtime."""

    def __init__(
        self, coordinator: VoiceCoordinator, live: LiveConnection,
        targets: tuple[InternalTarget, InternalTarget, InternalTarget], voice: str,
        *, pseudonymize: bool,
    ) -> None:
        self.coordinator = coordinator
        self.live = live
        self.asr, self.chat, self.tts = targets
        self.voice = voice
        self.pseudonymize = pseudonymize
        self.socket: WebSocket | None = None
        self._send_lock = asyncio.Lock()
        self._preroll: deque[bytes] = deque(maxlen=10)
        self._frames: list[bytes] = []
        self._voiced = self._quiet = 0
        self._last_frame = 0.0
        self._response: asyncio.Task[None] | None = None
        self._item_id: str | None = None
        self._playback_id: str | None = None
        self._drained: asyncio.Event | None = None

    async def attach(self, socket: WebSocket) -> None:
        async with AsyncSessionFactory() as db:
            record = await self.coordinator.validate(db, self.live, lock=True)
            record.status = "active"
            await db.commit()
        self.socket = socket
        self.live.phase = "listening"
        self.live.initialized.set()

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
            self._voiced = 0
            self._preroll.clear()
        self._last_frame = now
        # A few consecutive energetic frames avoid cutting the response on a single click.
        energetic = sum(sample * sample for (sample,) in struct.iter_unpack("<h", pcm)) >= 320 * 350**2
        if not self._frames:
            self._preroll.append(pcm)
            self._voiced = self._voiced + 1 if energetic else 0
            if self._voiced < 3:
                return
            await self.interrupt()
            self._frames = list(self._preroll)
            self._preroll.clear()
            self.live.user_speaking = True
            return
        self._frames.append(pcm)
        self._quiet = 0 if energetic else self._quiet + 1
        if self._quiet >= _QUIET_FRAMES or len(self._frames) >= MAX_TURN_FRAMES:
            self._submit()

    def flush_when_idle(self) -> None:
        if self._frames and asyncio.get_running_loop().time() - self._last_frame >= 0.65:
            self._submit()

    def _submit(self) -> None:
        pcm = b"".join(self._frames)
        self._frames.clear()
        self._quiet = self._voiced = 0
        self.live.user_speaking = False
        self.live.phase = "thinking"
        self.live.response_active = True
        self.live.turn_id = uuid4()
        self.live.diagnostic("voice.speech_stopped", turnId=str(self.live.turn_id))
        self._response = asyncio.create_task(self._answer(pcm))

    def playback_done(self, playback_id: str) -> None:
        if playback_id == self._playback_id and self._drained is not None:
            self._drained.set()

    async def interrupt(self) -> None:
        response = self._response
        if response is None or response.done():
            return
        response.cancel()
        await self.send({"audio": "clear"})
        await asyncio.gather(response, return_exceptions=True)

    async def close(self) -> None:
        response = self._response
        if response is not None and response is not asyncio.current_task():
            response.cancel()
            await asyncio.gather(response, return_exceptions=True)
        self.socket = None
        self._frames.clear()
        self._preroll.clear()

    def _remember(self, role: str, text: str) -> None:
        history = self.live.history
        history.append({"role": role, "content": text})
        limit = max(0, self.live.context_limit - len(self.live.instructions))
        size = sum(len(item["content"]) for item in history)
        while len(history) > 100 or (len(history) > 1 and size > limit):
            size -= len(history.pop(0)["content"])

    async def _answer(self, pcm: bytes) -> None:
        live = self.live
        answer = ""
        stopped_at = asyncio.get_running_loop().time()
        try:
            async with AsyncSessionFactory() as db:
                await self.coordinator.validate(db, live)
                asr = await resolve_voice_media(db, *self.asr)
            user_text = (await transcribe_voice_turn(asr, _wav(pcm))).strip()
            if not user_text:
                return
            await self.coordinator._transcript(live, f"user-{live.turn_id}", user_text, "user")
            self._remember("user", user_text)
            async with AsyncSessionFactory() as db:
                await self.coordinator.validate(db, live)
                result = await ProviderService.complete(
                    db, provider=self.chat[1], model=self.chat[0],
                    messages=[{"role": "system", "content": live.instructions}, *live.history],
                    tools=[], tool_choice="none", target_trust_level=live.trust,
                    pseudonymization_enabled=self.pseudonymize or effective_model_pseudonymization(self.chat[1], self.chat[0]),
                    max_output_tokens=320, timeout=60,
                )
            answer = result.content.strip()
            if not answer:
                return
            async with AsyncSessionFactory() as db:
                await self.coordinator.validate(db, live)
                tts = await resolve_voice_media(db, *self.tts)
            self._item_id = f"assistant-{live.turn_id}"
            await self.coordinator._item(live, self._item_id, "assistant")
            loop = asyncio.get_running_loop()
            playback_end = loop.time()
            async with aclosing(stream_voice_pcm(tts, answer, self.voice, force_pseudonymization=self.pseudonymize)) as chunks:
                async for chunk in chunks:
                    if not live.audio_buffer_pending:
                        live.audio_buffer_pending = True
                        live.phase = "speaking"
                        live.diagnostic("voice.audio_started", origin="turn", turnId=str(live.turn_id),
                                        speechStoppedToAudioMs=round((loop.time() - stopped_at) * 1000))
                    for offset in range(0, len(chunk), 4_800):
                        frame = chunk[offset:offset + 4_800]
                        # Bound the amount scheduled ahead of playback so clearing stays responsive.
                        await asyncio.sleep(max(0, playback_end - loop.time() - 0.35))
                        await self.send(frame)
                        playback_end = max(playback_end, loop.time()) + len(frame) / _PCM_BYTES_PER_SECOND
            self._drained = asyncio.Event()
            self._playback_id = uuid4().hex
            await self.send({"audio": "done", "playbackId": self._playback_id})
            async with asyncio.timeout(max(0, playback_end - loop.time()) + 5):
                await self._drained.wait()
            await self.coordinator._transcript(live, self._item_id, answer, "assistant")
            self._remember("assistant", answer)
        except asyncio.CancelledError:
            if self._item_id is not None:
                await self.coordinator._mark_interrupted(live, self._item_id)
                await self.coordinator._transcript(live, self._item_id, answer, "assistant")
                self._remember("assistant", "[Interrupted; this text may not have been heard.]\n" + answer)
            raise
        except (SessionServiceError, ProviderError, PseudonymizationError) as exc:
            code = exc.public_code if isinstance(exc, ProviderError) else str(exc) if isinstance(exc, PseudonymizationError) else exc.code
            await self.coordinator.stop(live.id, error_code=code)
        except Exception as exc:
            logger.warning("Internal voice turn failed: exception=%s", type(exc).__name__)
            await self.coordinator.stop(live.id, error_code="voice.connectionLost")
        finally:
            self._item_id = self._playback_id = self._drained = None
            live.response_active = live.audio_buffer_pending = False
            if live.phase not in {"closing", "ended"}:
                live.phase = "listening"

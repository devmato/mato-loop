"""Audio-only WebRTC client for the opt-in synthetic voice evaluation."""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from fractions import Fraction

from aiortc import (
    AudioStreamTrack,
    MediaStreamTrack,
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.mediastreams import MediaStreamError
from av import AudioFrame, AudioResampler

_RATE = 16_000
_SAMPLES = _RATE // 50
_SILENCE = bytes(_SAMPLES * 2)


class _Microphone(AudioStreamTrack):
    def __init__(self) -> None:
        super().__init__()
        self.frames: deque[bytes] = deque()
        self._next = 0.0
        self._pts = 0

    async def recv(self) -> AudioFrame:
        # Keep the RTP clock running through pauses without accumulating sleep drift.
        loop = asyncio.get_running_loop()
        await asyncio.sleep(max(0, self._next - loop.time()))
        if self.readyState != "live":
            raise MediaStreamError
        now = loop.time()
        if now - self._next >= 0.020:
            self._next = now
        self._next += 0.020
        frame = AudioFrame(format="s16", layout="mono", samples=_SAMPLES)
        frame.planes[0].update(self.frames.popleft() if self.frames else _SILENCE)
        frame.sample_rate = _RATE
        frame.time_base = Fraction(1, _RATE)
        frame.pts = self._pts
        self._pts += _SAMPLES
        return frame


class Peer:
    """One bidirectional audio track. The coordinator owns signaling and control."""

    def __init__(self, on_audio: Callable[[bytes], None]) -> None:
        # Don't inherit verbose SDP, packet or ICE candidate logging in the eval process.
        for name in ("aiortc", "aioice"):
            logger = logging.getLogger(name)
            if logger.isEnabledFor(logging.INFO):
                logger.setLevel(logging.WARNING)
        self._on_audio = on_audio
        self._reader: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        # As in the browser, use outbound ICE checks to the provider, not a third-party STUN service.
        self._pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self._mic = _Microphone()
        self._audio = self._pc.addTransceiver(self._mic, direction="sendrecv")
        self._pc.on("connectionstatechange", self._state_changed)

    def _state_changed(self) -> None:
        if self._pc.connectionState in {"connected", "failed", "closed"}:
            self._ready.set()

    async def offer(self) -> str:
        async with asyncio.timeout(5):
            await self._pc.setLocalDescription(await self._pc.createOffer())
        # There is no trickle channel. Use the description after ICE gathering.
        local = self._pc.localDescription
        if local is None or "a=candidate:" not in local.sdp:
            raise ConnectionError("WebRTC gathered no ICE candidates")
        return local.sdp

    async def answer(self, sdp: str) -> None:
        async with asyncio.timeout(15):
            try:
                await self._pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="answer"))
            except Exception:
                raise ConnectionError("Invalid WebRTC answer") from None
            track = self._audio.receiver.track
            if track is None or self._audio.currentDirection != "sendrecv":
                raise ConnectionError("WebRTC requires bidirectional audio")
            await self._ready.wait()
            if self._pc.connectionState != "connected":
                raise ConnectionError("WebRTC connection failed")
            self._reader = asyncio.create_task(self._receive(track))

    async def _receive(self, track: MediaStreamTrack) -> None:
        resampler = AudioResampler(format="s16", layout="mono", rate=24_000)
        while True:
            for frame in resampler.resample(await track.recv()):
                # PyAV planes can include alignment padding beyond the actual samples.
                self._on_audio(bytes(frame.planes[0])[: frame.samples * 2])

    async def send(self, pcm: bytes) -> None:
        """Queue one caller-paced 20 ms frame of 16 kHz mono PCM16."""
        if len(pcm) != len(_SILENCE):
            raise ValueError("Expected a 640-byte microphone frame")
        if self._pc.connectionState != "connected" or not self._reader or self._reader.done():
            raise ConnectionError("WebRTC audio unavailable")
        # Backpressure instead of a second, drifting clock on a busy test machine.
        async with asyncio.timeout(1):
            while len(self._mic.frames) >= 2:
                await asyncio.sleep(0.005)
        self._mic.frames.append(pcm)

    async def close(self) -> None:
        self._mic.stop()
        self._mic.frames.clear()
        async with asyncio.timeout(5):
            if self._reader is not None:
                self._reader.cancel()
                await asyncio.gather(self._reader, return_exceptions=True)
                self._reader = None
            await self._pc.close()

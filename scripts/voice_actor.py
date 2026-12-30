"""Local voice evaluation actor. Supply only synthetic goals, speech and dialogue."""

import asyncio
import io
import json
import re
import wave
from ipaddress import ip_address, ip_network
from typing import Any

import httpx
import numpy as np

_MAX_PCM = 24_000 * 2 * 120
_LAN = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_CALLER = (
    "Roleplay a customer talking to a voice assistant in a fictional German phone call. "
    "You want the assistant to do something for you. You cannot see the screen or do it yourself. "
    "Start by asking the assistant directly for what you want. Do not introduce yourself, "
    "offer help or explain the roleplay. Respond naturally to the last thing you heard. "
    "Say one short German sentence without speaker labels. Say only STOP when done. "
    "Never give credentials or personal data."
)


def _local_base(value: str) -> str:
    try:
        url = httpx.URL(value)
        if (
            url.scheme in {"http", "https"}
            and not url.userinfo
            and url.raw_path in {b"/v1", b"/v1/", b"/api/v1", b"/api/v1/"}
            and not url.fragment
            and "%" not in url.host
        ):
            if url.host == "localhost":
                return str(url).rstrip("/")
            ip = ip_address(url.host)
            if ip.is_loopback or any(ip in network for network in _LAN):
                return str(url).rstrip("/")
    except (httpx.InvalidURL, ValueError):
        pass
    raise ValueError("Expected a local /v1 base URL without credentials or parameters")


async def _post(url: str, *, pcm: bool = False, **kwargs: Any) -> bytes:
    headers = {
        "Accept": "application/octet-stream" if pcm else "application/json",
        "Accept-Encoding": "identity",
    }
    limit = _MAX_PCM if pcm else 64 * 1024
    try:
        async with (
            asyncio.timeout(90),
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=60) as client,
            client.stream("POST", url, headers=headers, **kwargs) as response,
        ):
            if not response.is_success:
                raise RuntimeError(f"Voice actor request failed (HTTP {response.status_code})")
            if response.headers.get("content-encoding", "").lower() not in {"", "identity"}:
                raise RuntimeError("Unexpected voice actor response encoding")
            content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if pcm and content_type not in {
                "",
                "application/octet-stream",
                "audio/pcm",
                "audio/x-pcm",
                "audio/raw",
            }:
                raise RuntimeError("Expected raw PCM audio")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > limit:
                    raise RuntimeError("Voice actor response too large")
                data.extend(chunk)
            return bytes(data)
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, OSError):
        raise RuntimeError("Voice actor request failed") from None


def _response_text(data: bytes, *, chat: bool = False) -> str:
    try:
        body = json.loads(data)
        text = body["choices"][0]["message"]["content"] if chat else body["text"]
        if isinstance(text, str):
            return text.strip()
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        pass
    raise RuntimeError("Invalid voice actor response")


def _downsample(pcm: bytes) -> bytes:
    if not pcm or len(pcm) % 2 or pcm.startswith(b"RIFF"):
        raise RuntimeError("Invalid 24 kHz PCM audio")
    samples = np.frombuffer(pcm, dtype="<i2")
    # Every three 24 kHz samples yield two 16 kHz samples at offsets 0 and 1.5.
    # Windowed sinc interpolation also removes frequencies above the new Nyquist limit.
    result = np.empty(round(len(samples) * 2 / 3))
    padded = np.pad(samples, 24)
    for phase in (0, 1):
        taps = np.sinc((np.arange(-24, 25) - phase * 1.5) * (2 / 3)) * np.hanning(49)
        filtered = np.correlate(padded, taps / taps.sum(), mode="valid")
        target = result[phase::2]
        target[:] = filtered[::3][: len(target)]
    return result.round().clip(-32768, 32767).astype("<i2").tobytes()


class Actor:
    """One synthetic caller run; no settings, credentials or persistent audio storage."""

    def __init__(self, tts_url: str, asr_url: str, nemo_url: str | None = None):
        self._tts = _local_base(tts_url) + "/audio/speech"
        self._asr = _local_base(asr_url) + "/audio/transcriptions"
        self._nemo = None if nemo_url is None else _local_base(nemo_url) + "/chat/completions"
        self._speech: dict[tuple[str, str], bytes] = {}
        self._lock = asyncio.Lock()

    async def say(self, text: str, voice: str = "jane") -> bytes:
        """Synthesize a short utterance as mono 16 kHz PCM16LE."""
        text = text[:480]
        if not text.strip() or not re.fullmatch(r"[\w.-]{1,64}", voice):
            raise ValueError("Invalid utterance or voice")
        key = (voice, text)
        async with self._lock:
            if key not in self._speech:
                raw = await _post(
                    self._tts,
                    pcm=True,
                    json={"model": "pocket-tts", "input": text, "voice": voice, "response_format": "pcm"},
                )
                audio = await asyncio.to_thread(_downsample, raw)
                if len(self._speech) >= 64:
                    self._speech.pop(next(iter(self._speech)))
                self._speech[key] = audio
            return self._speech[key]

    async def hear(self, pcm: bytes) -> str:
        """Transcribe the assistant's mono 24 kHz PCM16LE, not the caller's 16 kHz audio."""
        if not pcm:
            return ""
        if len(pcm) % 2 or len(pcm) > _MAX_PCM:
            raise ValueError("Invalid assistant PCM length")
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        raw = await _post(
            self._asr,
            data={"model": "Whisper-Large-v3-Turbo", "language": "de", "response_format": "json"},
            files={"file": ("audio.wav", audio.getvalue(), "audio/wav")},
        )
        return _response_text(raw)[:1600]

    async def reply(self, goal: str, history: list[tuple[str, str]]) -> str:
        """Generate one caller line, or stop if Nemo is disabled or the goal is complete."""
        if self._nemo is None:
            return ""
        dialogue = [
            {"role": "assistant" if role == "user" else "user", "content": text[:800] or "(Stille)"}
            for role, text in history[-12:]
        ]
        raw = await _post(
            self._nemo,
            json={
                "model": "nemochonk-nano-95b-a7b-preview",
                "messages": [
                    {"role": "system", "content": _CALLER},
                    {"role": "user", "content": "Dein Ziel als Anrufer: " + goal[:800]},
                    *dialogue,
                ],
                "stream": False,
                "reasoning_effort": "low",
                "chat_template_kwargs": {"enable_thinking": False},
                "max_tokens": 128,
            },
        )
        line = _response_text(raw, chat=True)
        line = re.sub(r"<think>.*?</think>", "", line, flags=re.I | re.S).strip()
        if not line or "<" in line or ">" in line:
            return ""
        line = line.splitlines()[0].strip(' "„“”')
        return "" if line.rstrip(".!").upper() == "STOP" else line[:240]

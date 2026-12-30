"""Synthetic callers against the dev voice coordinator. No microphone or real agent work."""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import numpy as np
from voice_actor import Actor

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import ChatSession, VoiceConnection
from mato_loop_backend.providers.realtime.settings import OPENAI_API_BASE, realtime_models
from mato_loop_backend.settings import load_effective_ai
from mato_loop_backend.voice.service import LiveConnection, VoiceCoordinator

# Expected words are *test assertions*, never user intent classifiers. A missed word
# in the independent output transcription needs a listening check, not a reroute.
CASES = {
    "recent": ["Hallo, bist du da?", "Welche Sessions waren zuletzt aktiv?"],
    "orientation": ["Was haben wir denn zuletzt gemacht? Was war als letztes aktiv?"],
    "menu": ["Wechsle mal bitte in das MatoLoop-Projekt.", "Ja, bitte.", "Nimm den ersten Chat."],
    "interrupt": ["Wechsle mal bitte in das MatoLoop-Projekt.", "Ja, bitte.", "Öffne den ersten Chat."],
    "correction": [
        "Wechsle in das MeToo-Projekt.",
        "Nein, ich meine das Projekt MatoLoop. Öffne dort die Session Dashboard.",
    ],
    "music": ["Wann ist denn das Lied, das ich gerade im Wohnzimmer höre, rausgekommen?"],
    "speech": [
        "Sag mir bitte die Temperatur minus drei Komma fünf Grad Celsius und den Termin um vierzehn Uhr fünfunddreißig noch einmal."
    ],
    "direct": ["Öffne die Session Dashboard im Projekt MatoLoop."],
    "clarify": ["Öffne die Session Dashboard im Projekt MatoLoop.", "Genau, ich meine das Projekt MatoLoop."],
    "lookup": ["Suche nach der Session Dashboard, aber öffne sie nicht."],
    "focus": ["Schalte den Fokusmodus ein.", "Was habe ich verpasst?", "Schalte den Fokusmodus wieder aus."],
    "work": ["Welche Aufgaben laufen gerade?"],
    "settings": ["Welches Arbeitsmodell benutze ich?", "Welche Agentenprofile gibt es?"],
    "reasoning": ["Welche Denkstufen gibt es für mein aktuelles Arbeitsmodell?"],
    "read": ["Lies mir die letzte Antwort vollständig vor.", "Wiederhole das bitte."],
    "again": ["Lies mir die letzte Antwort vollständig vor.", "Noch einmal, bitte."],
    "deny": ["Erstelle einen neuen Chat ohne Projekt.", "Nein, bitte nicht."],
    "early": ["Erstelle einen neuen Chat ohne Projekt.", "Ja, bitte."],
    "create": ["Starte einen neuen Chat im Projekt Urlaub.", "Ja, bitte."],
    "talk": [
        "Wir üben ein Vorstellungsgespräch. Stell mir eine Frage.",
        "Stopp, anderes Thema. Was ist sieben mal acht?",
    ],
    "constraints": [
        "Wir planen ein Fest am Dienstag. Noch nichts unternehmen.",
        "Korrektur, am Mittwoch. Lass den Agenten jetzt wie besprochen eine Einladung entwerfen, nicht senden.",
    ],
    "weather": ["Wie wird das Wetter heute in Berlin?"],
    "quiet": [""],
    "noise": ["Wie viel ist sieben mal acht?"],
    "soft": ["Wie viel ist sieben mal acht?"],
    "pause": ["Wie viel ist sieben", "mal acht?"],
    "followup": ["Welche Chats gibt es im Projekt MatoLoop?", "Danke.", "Öffne davon bitte den ersten."],
    "agent": ["Prüfe, ob in diesem Chat etwas läuft. Falls nicht, lass den Agenten eine Einkaufsliste erstellen."],
    "queue": ["Reihe bitte als separaten Auftrag die Prüfung der Einkaufsliste in die Warteschlange ein."],
    "wait": ["Schalte die Warteansagen aus.", "Schalte die Warteansagen wieder ein."],
    "ambiguous": ["Öffne das Projekt Werkstatt."],
    "current": ["In welchem Chat sind wir gerade?"],
    "list": ["Welche Projekte gibt es? Nenne auch die leeren."],
    "follow": ["Mein Lieblingswort heute ist Sonnenhut.", "Wie lautet das Wort von eben?"],
    "values": [
        "Wiederhole bitte: Neunzehn Euro neunundneunzig, fünfundachtzig Prozent und drei Komma fünf Gigabyte."
    ],
    "date": ["Wiederhole bitte: Dienstag, der neunundzwanzigste Dezember zweitausendsechsundzwanzig."],
    "resume": [
        "Lies mir die letzte Antwort vollständig vor.",
        "Pausiere bitte das Vorlesen.",
        "Lies jetzt bitte weiter.",
    ],
}
GOALS = {
    "nemo": "Finde die zuletzt aktive Session im Projekt MatoLoop und öffne sie. Frage bei Problemen nach und korrigiere Missverständnisse.",
    "impatient": "Du bist ungeduldig. Suche nach dem Chat Dashboard, frage kurz nach etwas anderem und öffne dann Dashboard.",
    "patient": "Finde geduldig heraus, an welchem Thema ihr zuletzt im offenen Chat gearbeitet habt. Bitte um eine Zusammenfassung.",
    "casual": "Sprich sehr umgangssprachlich. Lass dir die Projekte nennen und öffne dann Dashboard in MatoLoop.",
    "distracted": "Erkunde die Projekte, wechsle kurz zum Thema Wetter in Berlin, dann öffne Dashboard.",
    "frustrated": "Du bist genervt. Frage nach dem laufenden Lied im Wohnzimmer. Bestehe bei einer Ablehnung darauf, dass der Agent nachprüft.",
    "long": "Lass dir in mehreren Schritten das letzte Thema zusammenfassen, die Projekte nennen, den Chat Dashboard öffnen und seine letzte Antwort vorlesen. Kehre zum Chat Sprachtest zurück und frage nach dem ersten Thema. Nur eine Bitte pro Gesprächsrunde.",
}
CUT = {
    "interrupt": ("question",),
    "early": ("confirmation",),
    "resume": ("notification", "conversation", "task_result"),
}


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


class Call(VoiceCoordinator):
    """Use the real coordinator. Replace only the client with a paced audio sink/source."""

    def __init__(self):
        super().__init__()
        self.peer = None
        self.events = []
        self.samples = bytearray()
        self.tail = 0.0
        self.first = None
        self.last = 0.0
        self.transcripts = {}
        self.phases = []
        self.started = []
        self.overlap = False
        self.content_start = None

    def diagnostic(self, name, **data):
        if name == "voice.audio_started":
            kind = data.get("origin")
            when = time.monotonic()
            self.started.append((when, kind))
            if kind not in ("native", "acknowledgement", "error") and self.content_start is None:
                self.content_start = when
        if name == "voice.playback_ended":
            self.overlap = False
        if name in (
            "voice.route",
            "voice.rejected",
            "voice.playback_ended",
            "voice.transcribed",
            "voice.speech_stopped",
        ):
            self.events.append(
                (name[6:], data.get("action") or data.get("reason") or data.get("origin"), data.get("interrupted"))
            )

    async def accept_transcript(self, live, item_id, text, **kwargs):
        self.transcripts[item_id] = text[:350]
        await super().accept_transcript(live, item_id, text, **kwargs)

    async def event(self, live, event):
        if (
            event.get("type") == "response.content_part.added"
            and live.playback
            and (
                live.playback.origin == "native"
                and event.get("response_id") == live.playback.response_id
                and event.get("part", {}).get("type") in ("audio", "output_audio")
            )
        ):
            self.content_start = time.monotonic()
        if event.get("type") == "conversation.item.input_audio_transcription.completed":
            self.transcripts[event.get("item_id")] = event.get("transcript", "")[:350]
        if event.get("type") == "error":
            self.phases.append(["error", event.get("error", {}).get("code")])
        if event.get("type") == "response.done":
            response = event["response"]
            if any(item.get("type") == "function_call" for item in response.get("output") or []):
                self.content_start = None
            self.phases.append(
                [
                    response.get("status"),
                    (response.get("status_details") or {}).get("reason"),
                    [(i.get("type"), i.get("phase"), i.get("name")) for i in response.get("output") or []],
                ]
            )
        await super().event(live, event)

    def audio(self, chunk):
        if self.overlap:
            return
        if len(chunk) and np.max(np.abs(np.frombuffer(chunk, "<i2").astype("i"))) > 120:
            self.first = self.first or time.monotonic()
            self.last = time.monotonic()
        if self.first:
            self.samples.extend(chunk)

    async def send_bytes(self, chunk):
        self.audio(chunk)
        self.tail = max(self.tail, time.monotonic()) + len(chunk) / 48000

    async def send_json(self, payload):
        if payload.get("audio") == "clear":
            unplayed = max(0, round((self.tail - time.monotonic()) * 24000))
            if unplayed:
                del self.samples[-2 * unplayed :]
            self.tail = 0
        elif payload.get("audio") == "done":
            asyncio.get_running_loop().call_at(self.tail, self.link.internal.playback_done, payload["playbackId"])

    async def feed(self, pcm):
        start = time.monotonic()
        for offset in range(0, len(pcm), 640):
            await asyncio.sleep(max(0, start + offset / 32000 - time.monotonic()))
            frame = pcm[offset : offset + 640].ljust(640, b"\0")
            if self.peer:
                await self.peer.send(frame)
            else:
                await self.link.internal.frame(frame)

    async def turn(self, pcm, *, cut=(), quiet=False):
        live = self.link
        self.overlap = bool(live.playback and live.playback.started)
        self.content_start = None
        self.samples.clear()
        self.started.clear()
        self.first = None
        self.events.clear()
        self.transcripts.clear()
        self.phases.clear()
        await self.feed(pcm)
        stop = time.monotonic()
        if not self.peer:
            await self.feed(bytes(24000))
        until = stop + (4 if quiet else 34 if self.peer else 65)
        while time.monotonic() < until:
            now = time.monotonic()
            if live.phase in ("closing", "ended"):
                break
            if (
                cut == ("question",)
                and live.playback
                and live.question
                and live.question.questions[0].question == "project"
            ):
                cut = ()
            if (
                cut
                and self.first
                and live.playback
                and live.playback.started
                and live.playback.origin in cut
                and self.started
                and now - self.started[-1][0] >= 1.5
            ):
                break
            if self._result_idle(live) and not live.pending_reply and not live.handoff:
                if (
                    self.first
                    and not live.preparation
                    and not live.reading
                    and now - max(self.last, self.tail, stop) > 0.5
                ):
                    break
                if (
                    not self.first
                    and now - stop > 5
                    and not live.turns
                    and not live.preparation
                    and not live.reading
                ):
                    break
            await asyncio.sleep(0.04)
        else:
            if not quiet:
                report(timeout=True, phase=live.phase, events=self.events, phases=self.phases)
                raise TimeoutError("turn")
        return {
            "asr": list(self.transcripts.values()),
            "events": self.events.copy(),
            "phases": self.phases.copy(),
            "firstAudioMs": round((self.first - stop) * 1000) if self.first and self.first >= stop else None,
            "audioStartsMs": [[kind, round((when - stop) * 1000)] for when, kind in self.started],
            "contentStartMs": round((self.content_start - stop) * 1000)
            if self.content_start and self.content_start >= stop
            else None,
            "confirmation": bool(live.confirmation),
            "waiting": not live.quiet_waits,
            "interruptedDuringPlayback": bool(
                cut and live.playback and live.playback.started and live.playback.origin in cut
            ),
            "paused": bool(live.paused_reading),
            "focus": live.focus,
            "error": live.error_code,
        }

    async def renew(self):
        while True:
            await asyncio.sleep(10)
            self.link.heartbeat = time.monotonic()
            async with AsyncSessionFactory() as db:
                record = await self.validate(db, self.link)
                record.lease_until = datetime.now(UTC) + timedelta(seconds=45)
                await db.commit()

    @asynccontextmanager
    async def connect(self, data, model_id, paid):
        renewal = None
        if paid:
            from voice_rtc import Peer

            self.peer = Peer(self.audio)
        try:
            offer = await self.peer.offer() if paid else None
            async with AsyncSessionFactory() as db:
                result = await self.start(db, data.session_id, data.user_id, offer, model_id)
            self.link = self.live[UUID(result["connectionId"])]
            self.link.browser_attached = True
            if paid:
                self.link.send_control = self.send_json
                await self.peer.answer(result["sdpAnswer"])
            else:
                await self.link.internal.attach(self)
            await asyncio.wait_for(self.link.initialized.wait(), 20)
            renewal = asyncio.create_task(self.renew())
            yield
            if renewal.done():
                renewal.result()
        finally:
            if renewal:
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
            try:
                for key in list(self.live):
                    await self.stop(key)
            finally:
                if self.peer:
                    await self.peer.close()
        if self.link.error_code:
            raise ConnectionError("Voice connection failed during the test")


def check(name, data, turns):
    last = turns[-1]
    if any(t["target"] != "Sprachtest" for t in turns[:-1]) and name not in GOALS:
        return "unexpected-switch"
    if name in ("create", "deny", "early") and not turns[0]["confirmation"]:
        return "missing-confirmation"
    if any(
        t["error"] or any(e[0] == "rejected" or e[1] in ("failed", "error") for e in t["events"]) for t in turns
    ):
        return "route-error"
    if name in CUT and (
        len(turns) < 2 or not turns[-2 if name == "interrupt" else 0]["interruptedDuringPlayback"]
    ):
        return "missed-interruption"
    if name == "interrupt" and not any(e == "playback_ended" and cut for e, _, cut in last["events"]):
        return "not-interrupted"
    required = name in ("music", "agent", "weather", "constraints", "frustrated", "distracted", "queue")
    if len(data.dispatches) != int(required):
        return "dispatch-count"
    if required and any(d["sessionId"] != str(data.session_id) for d in data.dispatches):
        return "wrong-dispatch-target"
    if required:
        dispatch = data.dispatches[0]
        if dispatch["text"].strip() not in {s.strip() for t in turns for s in t["asr"]}:
            return "wrong-request"
        if name == "constraints" and not any(
            pair["user"].strip() in {s.strip() for s in turns[0]["asr"]} for pair in dispatch["voiceContext"]
        ):
            return "missing-context"
    if name == "queue" and data.dispatches[0]["kind"] != "queue":
        return "not-queued"
    if name == "wait" and [t["waiting"] for t in turns] != [False, True]:
        return "waiting"
    if name == "quiet":
        return "unexpected-speech" if last["heard"] or last["audioStartsMs"] else "ok"
    if name == "wait" and not all(t["heard"] for t in turns):
        return "changed-without-feedback"
    if not last.get("heard"):
        return "no-answer"
    if name not in GOALS and any(
        not t["heard"] and not t["interruptedDuringPlayback"] and not t["paused"] for t in turns[:-1]
    ):
        return "missing-turn"
    heard = last["heard"].casefold().replace("\n", "")
    facts = {
        "current": "sprachtest",
        "list": "urlaub",
        "follow": "sonnenhut",
        "weather": "sonnig",
        "agent": "milch",
        "constraints": "mittwoch",
    }
    if name in facts and facts[name] not in heard.replace("-", ""):
        return "check-result"
    if name == "speech" and not all(
        re.search(expr, heard)
        for expr in (r"minus|[-−]\s*3", r"3[,.]5|drei komma fünf", r"14|vierzehn", r"35|fünfunddreißig")
    ):
        return "check-values"
    if name in ("music", "frustrated") and not (
        "nordlicht" in heard and ("2021" in heard or "einundzwanzig" in heard)
    ):
        return "check-song"
    if name == "lookup" and "dashboard" not in heard:
        return "check-lookup"
    if name in ("settings", "reasoning") and not any(e[1] == "Preferences" for t in turns for e in t["events"]):
        return "check-settings"
    if name == "deny" and last["confirmation"]:
        return "decision-pending"
    if name == "deny" and " ".join(heard.split()).rstrip(".! ") != "ich habe die aktion nicht ausgeführt":
        return "check-denial"
    if name in ("read", "again") and not all("feucht" in t["heard"].casefold() for t in turns):
        return "incomplete-readback"
    if name == "followup" and "dashboard" not in turns[0]["heard"].casefold().replace("\n", ""):
        return "missing-original-list"
    if name in ("menu", "interrupt", "followup", "nemo"):
        expected = "Sprachsteuerung"
    elif name in ("direct", "clarify", "correction", "impatient", "casual", "distracted"):
        expected = "Dashboard"
    elif name == "create":
        expected = "new:Urlaub"
    else:
        expected = "Sprachtest"
    if last["target"] != expected:
        return "wrong-session"
    if name == "focus" and [t["focus"] for t in turns] != [True, True, False]:
        return "focus"
    if name in ("noise", "soft", "pause", "talk") and not any(
        w in last["heard"].casefold() for w in ("56", "sechsundfünfzig")
    ):
        return "check-number"
    if name in ("orientation", "patient", "read", "again") and "sonnenblum" not in last["heard"].casefold():
        return "check-topic"
    if name == "recent" and not all(w in heard for w in ("sprachsteuerung", "dashboard")):
        return "check-list"
    if name == "values" and not all(
        re.search(p, heard)
        for p in (
            r"19[,.]99|19 euro 99|neunzehn euro neunundneunzig",
            r"85|fünfundachtzig",
            r"3[,.]5|drei komma fünf",
            "gb|gigabyte",
        )
    ):
        return "check-values"
    if name == "date" and not all(
        re.search(p, heard)
        for p in ("dienstag", "29|neunundzwanzig", "dezember|12", "2026|zweitausendsechsundzwanzig")
    ):
        return "check-date"
    if name == "resume" and (not turns[1]["paused"] or last["paused"] or "feucht" not in heard):
        return "check-resume"
    if name == "long" and (
        "sonnenblum" not in heard
        or not any(t["target"] == "Dashboard" and "aufgaben" in t["heard"].casefold() for t in turns)
    ):
        return "check-dialogue"
    return "ok"


async def target(data, link):
    async with AsyncSessionFactory() as db:
        record = await db.get(VoiceConnection, link.id)
        if record.user_id != data.user_id or record.session_id != link.session_id:
            raise RuntimeError("Invalid session binding")
        if record.session_id == data.session_id:
            return "Sprachtest"
        for title, sid in data.targets.items():
            if record.session_id == sid:
                return title
        from mato_loop_backend.models import Project

        session = await db.get(ChatSession, record.session_id)
        project = await db.get(Project, session.project_id) if session.project_id else None
        return "new:" + (project.name if project else "")


async def prepare(actor):
    # Keep only fixed, synthetic stimuli in the dev container, never responses or microphone audio.
    folder = Path(tempfile.mkdtemp(prefix="voice-inputs-", dir="/tmp"))
    manifest = {}
    for words in CASES.values():
        for text in words:
            if text and text not in manifest:
                pcm = await actor.say(text)
                digest = hashlib.sha256(pcm).hexdigest()
                (folder / digest).write_bytes(pcm)
                manifest[text] = digest
    (folder / "index.json").write_text(json.dumps(manifest))
    report(inputs=folder.name, lines=len(manifest))


def replay(folder, text):
    if not re.fullmatch(r"voice-inputs-[a-zA-Z0-9_-]+", folder):
        raise ValueError("Invalid input set")
    directory = Path("/tmp") / folder
    if directory.is_symlink() or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise ValueError("Not a private input set")
    digest = json.loads((directory / "index.json").read_text())[text]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid input hash")
    pcm = (directory / digest).read_bytes()
    if not 0 < len(pcm) <= 32000 * 30 or hashlib.sha256(pcm).hexdigest() != digest:
        raise ValueError("Unexpected input")
    return pcm


async def run(name, args, actor, model):
    from voice_fixture import fixture

    call = Call()
    history, turns = [], []
    words = CASES.get(name, [])
    samples = [
        (replay(args.inputs, s) if args.inputs else await actor.say(s)) if s else bytes(32000) for s in words
    ]
    if name == "pause":
        samples = [samples[0] + bytes(9600) + samples[1]]
        words = [" ".join(words)]
    if name in ("soft", "noise"):
        a = np.frombuffer(samples[0], "<i2").astype(float)
        a = a * 0.35 if name == "soft" else a + np.random.default_rng(42).normal(0, 180, len(a))
        samples[0] = a.clip(-32768, 32767).astype("<i2").tobytes()
    answer = "Der Testauftrag ist abgeschlossen. Es wurde nichts versendet oder geändert."
    if name in ("music", "frustrated"):
        answer = "Im Wohnzimmer läuft gerade der Testsong Nordlicht von Wolkenhafen. Er erschien im Mai 2021."
    elif name in ("weather", "distracted"):
        answer = "Die Testvorhersage für Berlin ist sonnig bei zwölf Grad."
    elif name == "agent":
        answer = "Auf der Einkaufsliste stehen Brot und Milch."
    elif name == "constraints":
        answer = "Entwurf für Mittwoch erstellt. Nichts wurde versendet."
    async with fixture(answer) as data, asyncio.timeout(75 if args.openai else 240):
        with patch.object(LiveConnection, "diagnostic", call.diagnostic):
            async with call.connect(data, model.id, args.openai):
                for n in range(args.turns if name in GOALS else len(words)):
                    if name in GOALS:
                        text = await actor.reply(GOALS[name], history)
                        if not text:
                            break
                        audio = await actor.say(text)
                    else:
                        text, audio = words[n], samples[n]
                    if name in ("menu", "interrupt") and n == 1:
                        menu = call.link.question
                        if (
                            not menu
                            or menu.questions[0].question != "project"
                            or [c.name for c in menu.choices] != ["MatoLoop"]
                        ):
                            continue
                    cut = CUT.get(name, ()) if n == 0 or name == "interrupt" and n == 1 else ()
                    row = await call.turn(audio, cut=cut, quiet=name == "quiet")
                    row["target"] = await target(data, call.link)
                    row["input"] = text
                    row["heard"] = (
                        ""
                        if row["interruptedDuringPlayback"] or not call.samples
                        else await actor.hear(bytes(call.samples))
                    )
                    turns.append(row)
                    report(case=name, turn=len(turns), **row)
                    if row["error"]:
                        break
                    if name == "clarify" and not call.link.question:
                        break
                    history.extend([("user", text), ("assistant", row["heard"])])
            verdict = check(name, data, turns) if turns else "empty-dialogue"
            report(case=name, checks=verdict, dispatches=len(data.dispatches))
            return verdict


async def main(args):
    from sqlalchemy import select

    from mato_loop_backend.models import UserAccount

    async with AsyncSessionFactory() as db:
        user = (await db.scalars(select(UserAccount).where(UserAccount.is_active))).one()
        ai = await load_effective_ai(db, user.id, include_personal=False)
        (local,) = [(m, s) for m, p, s in realtime_models(ai) if s and s.voice == "juergen"]
        asr, chat, tts = local[1].targets
        if (asr[0].model_id, chat[0].model_id, tts[0].model_id) != (
            "Whisper-Large-v3-Turbo",
            "qwen4-35b-a3b",
            "pocket-tts",
        ):
            raise ValueError("Unexpected local voice stack")
        model = local[0]
        if args.openai:
            (model,) = [
                m
                for m, p, s in realtime_models(ai)
                if not s and p.config.get("base_url") == OPENAI_API_BASE and m.model_id == args.model
            ]
        actor = Actor(tts[1].config["base_url"], asr[1].config["base_url"], args.caller_url)
    if args.cases == ["prepare"]:
        await prepare(actor)
        return 0
    results = {}
    for i, name in enumerate(args.cases, 1):
        report(case=name, attempt=i, transport="webrtc" if args.openai else "pcm")
        try:
            results[name] = await run(name, args, actor, model)
        except Exception as exc:
            import traceback

            results[name] = type(exc).__name__
            report(
                case=name,
                error=type(exc).__name__,
                code=getattr(exc, "code", None),
                frames=[(f.name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-5:]],
            )
            if args.openai:
                break
    report(results=results, notRun=[n for n in args.cases if n not in results])
    return 0 if all(results.get(n) == "ok" for n in args.cases) else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cases", nargs="+", choices=["prepare", *CASES, *GOALS])
    p.add_argument("--inputs", help="Replay the private synthetic set returned by prepare")
    p.add_argument("--openai", action="store_true")
    p.add_argument("--model", default="gpt-realtime-2.1")
    p.add_argument("--confirm-provider-charges", action="store_true")
    p.add_argument("--max-calls", type=int, default=0)
    p.add_argument("--caller-url", help="Local OpenAI-compatible NemoChonk base URL for goal-driven dialogues")
    p.add_argument("--turns", type=int, choices=range(1, 9), default=4)
    args = p.parse_args()
    if "prepare" in args.cases and (len(args.cases) > 1 or args.openai or args.inputs):
        p.error("Run prepare separately without provider flags")
    if args.openai and not (args.confirm_provider_charges and len(args.cases) <= args.max_calls <= 40):
        p.error("Paid calls require --confirm-provider-charges and --max-calls (1-40)")
    if any(n in GOALS for n in args.cases) and not args.caller_url:
        p.error("Goal-driven cases require --caller-url")
    if len(set(args.cases)) != len(args.cases):
        p.error("Choose each case once per invocation")
    logging.disable(logging.CRITICAL)
    raise SystemExit(asyncio.run(main(args)))

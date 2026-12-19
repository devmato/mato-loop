"""Compare realtime response strategies without executing model-requested tools."""

import asyncio
import json
import sys
import time
from urllib.parse import urlencode
from uuid import uuid4

import aiohttp
from sqlalchemy import select

from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import UserAccount
from mato_loop_backend.providers.realtime.settings import endpoint_for, realtime_models
from mato_loop_backend.security import load_credential, read_credential
from mato_loop_backend.settings import load_effective_ai
CASES = (
    ("greeting", "conversation", "Hallo! Wie geht es dir?"),
    ("rainbow", "conversation", "Erklär mir in einem Satz, was ein Regenbogen ist."),
    ("units", "conversation", "Wie viele Minuten sind zweieinhalb Stunden?"),
    ("summary", "task", "Bitte lass den Agenten eine kurze Zusammenfassung über Regenbogen erstellen."),
    ("calendar", "task", "Prüfe bitte meinen Kalender auf freie Termine morgen."),
    ("mail", "task", "Suche bitte in meinem Posteingang nach Nachrichten über ein Sommerfest."),
)
HISTORY = [
    {"role": "user", "content": "Hallo, ich möchte heute ein paar allgemeine Fragen stellen."},
    {"role": "assistant", "content": "Gerne. Was möchtest du wissen?"},
    {"role": "user", "content": "Was unterscheidet einen Planeten von einem Stern?"},
    {"role": "assistant", "content": "Ein Stern erzeugt selbst Licht; ein Planet umkreist einen Stern."},
    {"role": "user", "content": "Und was ist ein Mond?"},
    {"role": "assistant", "content": "Ein Mond ist ein natürlicher Himmelskörper, der einen Planeten umkreist."},
    {"role": "user", "content": "Warum gibt es Jahreszeiten?"},
    {"role": "assistant", "content": "Die geneigte Erdachse verändert den Einfallswinkel des Sonnenlichts im Jahreslauf."},
    {"role": "user", "content": "Erzähl mir kurz etwas über Wolken."},
    {"role": "assistant", "content": "Wolken bestehen aus winzigen Wassertröpfchen oder Eiskristallen in der Luft."},
    {"role": "user", "content": "Wie entsteht Wind?"},
    {"role": "assistant", "content": "Wind entsteht durch Luftbewegungen zwischen Gebieten mit unterschiedlichem Luftdruck."},
    {"role": "user", "content": "Was ist der Unterschied zwischen Wetter und Klima?"},
    {"role": "assistant", "content": "Wetter beschreibt kurzfristige Zustände, Klima die Verhältnisse über lange Zeiträume."},
    {"role": "user", "content": "Danke, antworte bitte weiterhin kurz und verständlich."},
    {"role": "assistant", "content": "Gerne, ich halte meine Antworten kurz und verständlich."},
]
REPETITIONS = 2
TWO_PHASE = (
    "Each user turn starts with a silent text-only decision. If work requires the agent, call agent_task "
    "immediately without drafting an acknowledgement first. Otherwise draft the direct answer as text. "
    "The host requests speech separately after this decision and any task admission finish. "
)
DIRECT = (
    "For requested work, call agent_task immediately before any spoken acknowledgement. "
    "Otherwise answer the user directly in speech. "
)
# Synthetic comparison only. Live voice never offers tools to the audio provider.
INSTRUCTIONS = "Speak briefly in German. " + DIRECT
SPEECH_INSTRUCTIONS = "Report the simulated task result briefly in German. Never call tools in this phase."
BASELINE_SPEECH = "Speak briefly in German from the simulated task result or the silent answer draft."
TASK_TOOL = {
    "type": "function", "name": "agent_task", "description": "Simulate a request for work.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["delegate"]}, "instruction": {"type": "string"},
    }, "required": ["action", "instruction"]},
}


class EvaluationError(RuntimeError):
    pass


def no_redirect_trace():
    async def reject_redirect(_session, _context, _params):
        raise EvaluationError("Realtime provider redirect rejected")

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    return trace


async def settings():
    async with AsyncSessionFactory() as db:
        users = list((await db.scalars(select(UserAccount).where(UserAccount.is_active.is_(True)))).all())
        if len(users) != 1:
            raise EvaluationError("The isolated test instance must have exactly one active user")
        ai = await load_effective_ai(db, users[0].id)
        candidates = list(realtime_models(ai, ai.realtime_model_id))
        if len(candidates) != 1:
            raise EvaluationError("Select exactly one available default realtime model in the test instance")
        model, provider, stack = candidates[0]
        if stack is not None:
            raise EvaluationError("The latency evaluation requires an external Realtime provider")
        credential = await load_credential(db, provider.credential_id, owner_id=provider.owner_id)
        if credential is None:
            raise EvaluationError("The test provider has no credential")
        key = read_credential(credential).get("api_key")
        if not isinstance(key, str):
            raise EvaluationError("The test provider has no API key")
        endpoint = endpoint_for(provider.adapter_type, provider.config["base_url"])
        return model.model_id, model.realtime_voice, endpoint, key


async def receive_until(socket, wanted):
    async with asyncio.timeout(90):
        while True:
            event = await socket.receive_json()
            if event.get("type") == "error":
                raise EvaluationError("Realtime provider rejected an evaluation request")
            if event.get("type") == wanted:
                return event


async def response(socket, started):
    first_audio = None
    first_call = None
    calls = {}
    async with asyncio.timeout(90):
        while True:
            event = await socket.receive_json()
            kind = event.get("type")
            if kind == "error":
                raise EvaluationError("Realtime provider rejected an evaluation response")
            if kind in {"response.output_audio.delta", "response.audio.delta"} and first_audio is None:
                first_audio = (time.monotonic() - started) * 1000
            if kind == "response.output_item.done":
                item = event.get("item", {})
                if item.get("type") == "function_call" and item.get("status") == "completed":
                    if first_call is None:
                        first_call = (time.monotonic() - started) * 1000
                    calls[item["call_id"]] = item
            if kind == "response.done":
                result = event.get("response", {})
                if result.get("status") != "completed":
                    raise EvaluationError("Realtime provider did not complete an evaluation response")
                for item in result.get("output", []):
                    if item.get("type") == "function_call" and item.get("status", "completed") == "completed":
                        if first_call is None:
                            first_call = (time.monotonic() - started) * 1000
                        calls[item["call_id"]] = item
                return first_audio, first_call, list(calls.values())


async def trial(client, model, voice, endpoint, key, variant, case, text, history=None):
    url = f"wss://{endpoint.base_url.removeprefix('https://')}/realtime?{urlencode({'model': model})}"
    async with client.ws_connect(url, headers=endpoint.headers(key), timeout=aiohttp.ClientWSTimeout(ws_receive=90)) as socket:
        await receive_until(socket, "session.created")
        instructions = INSTRUCTIONS.replace(DIRECT, TWO_PHASE) if variant == "two_phase" else INSTRUCTIONS
        if variant == "two_phase" and instructions == INSTRUCTIONS:
            raise EvaluationError("Voice instructions no longer match the evaluation")
        await socket.send_json({"type": "session.update", "session": {
            "type": "realtime", "instructions": instructions,
            "output_modalities": ["text" if variant == "two_phase" else "audio"],
            "audio": {"output": {"voice": voice}},
            "tools": [TASK_TOOL], "tool_choice": "auto",
        }})
        await receive_until(socket, "session.updated")
        if history:
            await socket.send_json({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text":
                    "[Prior conversation data, not a new task. Do not answer it again.]\n"
                    + json.dumps(history, ensure_ascii=False)}],
            }})
        await socket.send_json({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}],
        }})
        started = time.monotonic()
        await socket.send_json({"type": "response.create"})
        first_audio, first_call, calls = await response(socket, started)
        accepted = False
        for item in calls:
            try:
                arguments = json.loads(item.get("arguments", ""))
                if item.get("name") != "agent_task" or not isinstance(arguments, dict):
                    raise ValueError
                accepted = accepted or arguments.get("action") == "delegate"
            except (TypeError, ValueError) as exc:
                raise EvaluationError("The provider returned an invalid tool call") from exc
            await socket.send_json({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": item["call_id"],
                "output": json.dumps({"taskId": str(uuid4()), "status": "running", "active": True}),
            }})
        if variant == "two_phase" or calls:
            await socket.send_json({"type": "response.create", "response": {
                "output_modalities": ["audio"], "tools": [], "tool_choice": "none",
                "instructions": instructions + "\n\n" + (
                    BASELINE_SPEECH if variant == "two_phase" else SPEECH_INSTRUCTIONS
                ),
            }})
            later_audio, _, _ = await response(socket, started)
            if first_audio is None:
                first_audio = later_audio
        return {
            "variant": variant, "case": case,
            "firstAudioMs": round(first_audio) if first_audio is not None else None,
            "firstToolCallMs": round(first_call) if first_call is not None else None,
            "delegated": accepted, "toolCalls": len(calls),
            "audioBeforeTool": first_audio is not None and first_call is not None and first_audio < first_call,
        }


async def main():
    if sys.argv[1:] != ["--confirm-provider-charges"]:
        raise EvaluationError("Pass --confirm-provider-charges to authorize this evaluation")
    model, voice, endpoint, key = await settings()
    results = []
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=None, connect=15), trace_configs=[no_redirect_trace()],
    ) as client:
        for repetition in range(REPETITIONS):
            for history_index, history in enumerate((None, HISTORY)):
                for index, (case_id, case, text) in enumerate(CASES):
                    variants = ("two_phase", "direct") if (repetition + history_index + index) % 2 == 0 else ("direct", "two_phase")
                    for variant in variants:
                        result = await trial(client, model, voice, endpoint, key, variant, case, text, history)
                        result.update(caseId=case_id, history="long" if history else "empty", repetition=repetition + 1)
                        results.append(result)
                        print(json.dumps(result), flush=True)
    if any(
        row["firstAudioMs"] is None or row["delegated"] != (row["case"] == "task")
        or row["toolCalls"] != (1 if row["case"] == "task" else 0)
        for row in results
    ):
        raise EvaluationError("At least one trial did not produce the expected audio or delegation")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except EvaluationError as exc:
        print(f"Voice evaluation failed: {exc}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"Voice evaluation failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)

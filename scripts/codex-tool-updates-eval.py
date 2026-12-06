"""Probe the Codex Responses route without dispatching tools or enabling models in settings."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.providers import service
from mato_loop_backend.providers.base import ProviderError, ProviderTurnState
from mato_loop_backend.providers.codex import socket as codex_socket
from mato_loop_backend.providers.codex.oauth import CODEX_RESPONSES_URL
from mato_loop_backend.providers.openai_compatible import _responses_body
from mato_loop_backend.session_cache_eval import initialize, install
from mato_loop_backend.settings.effective import load_effective_ai


def schema(name):
    return {"name": name, "description": "Read a test-only constant.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}


async def probe(db, provider, model, transport):
    key = uuid4().hex
    messages = [{"role": "user", "content": "Reply only OK without calling any tool. Synthetic fixture " + key
                 + "\n" + "\n".join(f"Synthetic inventory row {i}: {i * 3}." for i in range(320))}]
    state = ProviderTurnState()
    rows = []
    for index in range(2):
        if index:
            messages.append({"role": "user", "content": "Call synthetic_added exactly once with no arguments."})
        tools = [schema("synthetic_base"), *([schema("synthetic_added")] if index else [])]
        options = dict(provider=provider, model=model, messages=messages, tools=tools, prompt_cache_key=key,
                       pseudonymization_enabled=True, timeout=30)
        prepared = await service.ProviderService.prepare_request(**options)
        body = _responses_body(prepared.request)
        events = []
        row = {"round": index + 1, "transportEvents": events}
        rows.append(row)
        try:
            response = await service.ProviderService.complete(
                db, **options, prepared_request=prepared, turn_state=state, safety_reserve_tokens=512,
                on_transport_event=lambda event, data, events=events: events.append({"event": event, **data}),
            )
        except ProviderError as exc:
            row["error"] = exc.public_code
            break
        row.update(calls=[call.name for call in response.tool_calls], input=response.usage.get("input_tokens"),
                   cached=response.usage.get("cached_input_tokens"), additions=[tool["name"]
                       for item in body["input"] if item.get("type") == "additional_tools" for tool in item["tools"]])
        if not index and response.tool_calls:
            break
        messages.append({"role": "assistant", "content": response.content, "source_message_id": str(uuid4()),
                         "provider_data": response.provider_data})
    passed = (len(rows) == 2 and rows[-1].get("calls") == ["synthetic_added"]
              and rows[-1].get("additions") == ["synthetic_added"]
              and bool(rows[-1]["transportEvents"]) and rows[-1]["transportEvents"][-1]["transport"] == transport)
    return {"model": model.model_id, "transport": transport, "passed": passed, "rounds": rows}


async def run(args):
    if not os.environ.get("MATO_LOOP_CACHE_EVAL_LEDGER"):
        raise RuntimeError("Run in the isolated cache evaluation backend")
    report = Path("/data") / f"codex-tool-updates-{uuid4().hex[:8]}.json"
    ledger = str(report.with_suffix(".sqlite"))
    initialize(ledger, args.confirm_provider_requests, 0)
    install(ledger)
    rows = []
    async with AsyncSessionFactory() as db:
        ai = await load_effective_ai(db, args.user_id)
        provider, = [p for p in ai.providers if p.enabled and p.credential_id and p.adapter_type == "openai-codex"]
        models = [m for m in ai.models if m.provider_id == provider.id and m.supports_tools
                  and not m.discovery_metadata.get("service_tier") and not m.model_id.endswith(("-fast", "-ultrafast"))]
        if args.model:
            models = [model for model in models if model.model_id in args.model]
        if not models or args.confirm_provider_requests < 4 * len(models):
            raise RuntimeError("Select standard models and authorize at least four requests per model")
        for model in models:
            model = model.model_copy(update={"config": {**model.config,
                                    "responses_tool_updates_endpoint": CODEX_RESPONSES_URL}})
            for transport in ("websocket", "http"):
                os.environ["MATO_LOOP_CODEX_WEBSOCKET_ENABLED"] = str(transport == "websocket").lower()
                get_runtime_config.cache_clear()
                row = await probe(db, provider, model, transport)
                rows.append(row)
                print(json.dumps(row), flush=True)
    with closing(sqlite3.connect(f"file:{ledger}?mode=ro", uri=True)) as log:
        sends = log.execute("SELECT kind, size FROM sends ORDER BY rowid").fetchall()
    with report.open("x") as output:
        json.dump({"results": rows, "sends": sends}, output, indent=2)
    print(f"Report: {report}; upstream attempts: {len(sends)}")
    return not all(row["passed"] for row in rows)


async def main(args):
    try:
        return await run(args)
    finally:
        await codex_socket.close_idle()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id", type=UUID, required=True)
    parser.add_argument("--model", action="append", help="Exact standard model ID; repeat to select multiple models")
    parser.add_argument("--confirm-provider-requests", type=int, required=True, help="Hard Codex upstream request budget")
    raise SystemExit(asyncio.run(main(parser.parse_args())))

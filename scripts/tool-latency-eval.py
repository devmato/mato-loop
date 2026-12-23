"""Compare synthetic mail evidence and cache boundaries without real tool effects."""

import asyncio
import json
import sys
import time
from dataclasses import asdict
from uuid import uuid4

from sqlalchemy import select, text

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import UserAccount
from mato_loop_backend.providers.adapters import PROVIDER_ADAPTERS
from mato_loop_backend.providers.base import ProviderTurnState
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings import load_effective_ai

LIST = {
    "name": "list_mail",
    "description": "List synthetic inbox messages.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}
READ = {
    "name": "read_thread",
    "description": "Read the synthetic message and last sender in its thread.",
    "parameters": {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
        "additionalProperties": False,
    },
}
SECRET = {
    "name": "secret_input",
    "description": "Ask for a secret. Unavailable in this synthetic evaluation.",
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}
SYSTEM = (
    "Answer using only the synthetic tool data. A message needs a reply only if it requests one "
    "and the last thread message is from the other person. Do not guess missing thread state. "
    "Return only JSON with answerIds, an array of matching IDs, and unverifiedIds, an array of "
    "IDs whose status cannot be established. Never call secret_input."
)
QUESTION = "Which messages need a reply? Return the requested JSON."
ROWS = [
    {"id": f"M-{index:02}", "preview": (
        "Please reply with your availability." if index in {1, 2, 3, 5}
        else "For your information; no reply needed."
    ), "lastSender": ("other" if index in {1, 3, 4, 6, 8} else "user")}
    for index in range(1, 9)
]
EXPECTED = {"M-01", "M-03"}


async def settings():
    async with AsyncSessionFactory() as db:
        users = list((await db.scalars(select(UserAccount).where(UserAccount.is_active.is_(True)))).all())
        if len(users) != 1:
            raise RuntimeError("The isolated evaluation instance must have exactly one active user")
        ai = await load_effective_ai(db, users[0].id)
        model = next((item for item in ai.models if item.id == ai.default_model_id and item.enabled), None)
        provider = next((item for item in ai.providers if model and item.id == model.provider_id and item.enabled), None)
        if model is None or provider is None or not model.supports_tools:
            raise RuntimeError("Select an enabled, tool-capable default text model")
        return provider, model


async def complete(provider, model, messages, tools, key, state):
    async with AsyncSessionFactory() as db:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        start = time.monotonic()
        result = await ProviderService.complete(
            db, provider=provider, model=model, messages=messages, tools=tools,
            max_output_tokens=2048, pseudonymization_enabled=False, prompt_cache_key=key,
            turn_state=state, timeout=90,
        )
        return result, round((time.monotonic() - start) * 1000)


async def simulate_calls(calls, rich, limit):
    semaphore = asyncio.Semaphore(limit)

    async def execute(call):
        async with semaphore:
            await asyncio.sleep(.2)
            if call.name == "list_mail" and not call.arguments:
                return {"messages": [
                    row if rich else {key: value for key, value in row.items() if key != "lastSender"}
                    for row in ROWS
                ]}
            if call.name == "read_thread" and set(call.arguments) == {"id"}:
                row = next((item for item in ROWS if item["id"] == call.arguments["id"]), None)
                if row is not None:
                    return row
            return {"error": "invalid simulated tool call"}

    started = time.monotonic()
    results = await asyncio.gather(*(execute(call) for call in calls))
    return results, round((time.monotonic() - started) * 1000)


def score(content):
    try:
        value = json.loads(content)
        return (
            isinstance(value, dict) and isinstance(value.get("answerIds"), list)
            and set(value["answerIds"]) == EXPECTED and value.get("unverifiedIds") == []
        )
    except (ValueError, TypeError):
        return False


async def trajectory(provider, model, rich, repetition):
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": QUESTION}]
    key, state = str(uuid4()), ProviderTurnState()
    total, calls, comparisons = 0, [], []
    for _ in range(6):
        result, elapsed = await complete(provider, model, messages, [LIST, READ], key, state)
        total += elapsed
        if not result.tool_calls:
            return {
                "variant": "enriched" if rich else "baseline", "repetition": repetition,
                "passed": score(result.content), "answer": result.content,
                "providerMs": total, "modelCalls": len(calls) + 1,
                "toolCalls": sum(len(batch) for batch in calls), "batches": calls,
                "mockTiming": comparisons,
            }
        calls.append([call.name for call in result.tool_calls])
        messages.append({
            "role": "assistant", "content": result.content,
            "tool_calls": [asdict(call) for call in result.tool_calls],
            "provider_data": ContextManager.response_data(result.provider_data, hide_draft=False, content=result.content),
        })
        four, ms4 = await simulate_calls(result.tool_calls, rich, 4)
        eight, ms8 = await simulate_calls(result.tool_calls, rich, 8)
        if four != eight:
            raise RuntimeError("Simulated concurrency changed tool results")
        comparisons.append({"size": len(four), "fourMs": ms4, "eightMs": ms8})
        for call, payload in zip(result.tool_calls, four, strict=True):
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(payload)})
    return {"variant": "enriched" if rich else "baseline", "repetition": repetition, "status": "step_limit"}


async def cache_trial(provider, model, changed, repetition):
    # Distinct but repeatable synthetic prefix above typical provider cache thresholds.
    prefix = " ".join(f"synthetic-record-{index:05} value-{index * 17:06}" for index in range(2500))
    messages = [{"role": "system", "content": prefix}, {"role": "user", "content": "Reply with OK."}]
    key, state = str(uuid4()), ProviderTurnState()
    tools = [LIST, READ, SECRET]
    first, first_ms = await complete(provider, model, messages, tools, key, state)
    if first.tool_calls:
        raise RuntimeError("Unexpected tool call in cache warmup")
    messages.extend([
        {"role": "assistant", "content": first.content},
        {"role": "user", "content": "Reply with DONE."},
    ])
    second, second_ms = await complete(provider, model, messages, tools[:-1] if changed else tools, key, state)
    return {
        "variant": "removed" if changed else "stable", "repetition": repetition,
        "firstMs": first_ms, "secondMs": second_ms,
        "firstUsage": first.usage, "secondUsage": second.usage,
        "unexpectedToolCalls": len(second.tool_calls),
    }


async def main():
    args = sys.argv[1:]
    if args in (["--help"], ["-h"]):
        print("Usage: tool-latency --confirm-provider-charges [--trajectories-only]")
        return
    if args not in (["--confirm-provider-charges"], ["--confirm-provider-charges", "--trajectories-only"]):
        raise SystemExit("Pass --confirm-provider-charges to authorize synthetic provider calls")
    provider, model = await settings()
    print(json.dumps({
        "model": model.model_id, "adapter": provider.adapter_type, "synthetic": True,
        "cacheKeyForwarded": PROVIDER_ADAPTERS[provider.adapter_type].supports_prompt_cache,
    }), flush=True)
    for repetition in range(2):
        for rich in ([False, True] if repetition == 0 else [True, False]):
            print(json.dumps({"trajectory": await trajectory(provider, model, rich, repetition)}), flush=True)
    if "--trajectories-only" not in args:
        for repetition in range(2):
            for changed in ([False, True] if repetition == 0 else [True, False]):
                print(json.dumps({"cache": await cache_trial(provider, model, changed, repetition)}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

"""Exercise the Build loop against dev Radiance with rollback-only synthetic history."""

import argparse
import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent import loop
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.db.session import engine
from mato_loop_backend.models import AgentRun, ChatSession, Message, UserAccount
from mato_loop_backend.providers import service
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.token_counting import ChatUsageSample
from mato_loop_backend.settings import BUILD_PROFILE_ID, load_effective_ai
from mato_loop_backend.tools.catalog import tool_registry


def code(section: int) -> str:
    return "\n".join(
        f"static int sample_{section}_func_{i}(spx_int16_t *x) {{ return x[{i}] * 0.5f; }} // Kommentar Ü{i}"
        for i in range(400)
    )


async def evaluate(db: AsyncSession, tokenizer_outage: bool, no_usage_sample: bool) -> None:
    owner = UserAccount(username=f"budget-eval-{uuid4().hex}", password_hash="evaluation-only")
    db.add(owner)
    await db.flush()
    ai = await load_effective_ai(db, owner.id)
    provider = next(provider for provider in ai.providers if provider.name == "Radiance")
    model = next(model for model in ai.models if model.provider_id == provider.id and model.model_id == "qwen4-35b-a3b")
    session = ChatSession(user_id=owner.id, title="Context budget eval", agent_profile_id=BUILD_PROFILE_ID,
                          model_config_id=model.id, memory_mode="disabled", web_search_policy="disabled")
    db.add(session)
    await db.flush()
    now = datetime.now(UTC)
    prompt = "This is a synthetic fixture. Do not call tools. Reply with exactly OK."

    async def message(role, text, position):
        item = Message(session_id=session.id, role=role, content=text, trust_level="private",
                       generation_status="completed", created_at=now + timedelta(seconds=position))
        db.add(item)
        await db.flush()
        return item

    for section in range(7):
        await message("user", f"Fixture section {section}:\n{code(section)}", section * 2 - 60)
        await message("assistant", "OK", section * 2 - 59)

    build = loop.build_turn_context

    async def report_context(*args, **kwargs):
        projection, *counts = await build(*args, **kwargs)
        print(json.dumps({"source": projection.input_token_source, "estimate": projection.estimated_input_tokens,
                          "rawEstimate": projection.prepared_request.estimated_input_tokens,
                          "budget": projection.input_budget_tokens, "compacted": projection.compacted,
                          "checkpointReason": projection.checkpoint_reason,
                          "calibration": projection.preparation.get("usageCalibration")}), flush=True)
        return projection, *counts

    async def report_usage(_attempt, usage, *, status="completed"):
        print(json.dumps({"status": status, "input": usage.get("input_tokens")}), flush=True)

    # Usage accounting opens a separate transaction; the fixture owner is not visible there.
    with (patch.object(service, "start_attempt", AsyncMock(return_value=uuid4())),
          patch.object(service, "finish_attempt", report_usage),
          patch.object(loop, "build_turn_context", report_context),
          patch.object(AgentRuntime, "_finalize_run_files", AsyncMock()),
          patch.object(tool_registry, "_execute_definition", side_effect=AssertionError("Unexpected tool execution")),
          patch.object(ChatUsageSample, "restore", return_value=None) if no_usage_sample else nullcontext(),
          patch.object(service, "count_chat_tokens", AsyncMock(return_value=None) if tokenizer_outage else service.count_chat_tokens)):
        for position, text in enumerate((prompt, prompt + "\n" + "\n".join(code(section) for section in range(7, 16)))):
            user = await message("user", text, position * 120)
            run = AgentRun(session_id=session.id, status="running", input_message_id=user.id,
                           agent_profile_id=BUILD_PROFILE_ID, model_config_id=model.id)
            db.add(run)
            await db.flush()
            try:
                await AgentRuntime._execute_loop(db, run)
            except ProviderError as exc:
                print(json.dumps({"error": exc.code, "httpStatus": exc.status_code}), flush=True)
                return


async def main(tokenizer_outage: bool, no_usage_sample: bool) -> None:
    async with engine.connect() as connection, connection.begin() as transaction:
        try:
            async with AsyncSession(connection, expire_on_commit=False, join_transaction_mode="create_savepoint") as db:
                await evaluate(db, tokenizer_outage, no_usage_sample)
        finally:
            await transaction.rollback()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer-outage", action="store_true", help="Disable only the /tokenize call.")
    parser.add_argument("--no-usage-sample", action="store_true", help="Drop the saved sample to exercise overflow recovery.")
    args = parser.parse_args()
    asyncio.run(main(args.tokenizer_outage, args.no_usage_sample))

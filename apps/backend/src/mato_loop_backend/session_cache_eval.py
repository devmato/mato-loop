from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from sqlalchemy import func, select

from mato_loop_backend.agent.context import input_limits
from mato_loop_backend.agent.projection import checkpoint_header
from mato_loop_backend.auth.sessions import create_login_session, remove_login_session
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory, engine
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    ContextSummary,
    Message,
    TokenUsage,
    UserAccount,
)
from mato_loop_backend.providers.base import chat_media_limit
from mato_loop_backend.providers.responses_socket import IDLE_TIMEOUT_SECONDS
from mato_loop_backend.sessions.service import ACTIVE_RUN_STATUSES
from mato_loop_backend.settings import (
    SettingsStore,
    effective_model_pseudonymization,
    effective_model_trust,
    load_effective_ai,
)
from mato_loop_backend.settings.models import AgentRuntimeSettings, ReasoningEffort

TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled"}
TERMINAL_TITLE_STATUSES = {"completed", "failed", "skipped"}
_INVENTORY_REFERENCE = 'CEDARFINCH'
_IMAGE_HALVES = ('red', 'blue')
_TRANSPORT_PROVIDERS = {"openai-codex": "codex", "github-copilot": "copilot", "openai-compatible": "compatible"}
DEFAULT_MODELS = {
    "anthropic": "claude-haiku-5-5",
    "lemonade": "Qwen3.6-35B-A3B-MTP-GGUF",
    "openai-codex": "openai-codex/gpt-5.6-sol",
}


def _cache_metrics(
    input_tokens: int | None, cached_tokens: int | None, previous: dict[str, Any] | None
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "rawCacheHitRate": round(cached_tokens / input_tokens, 4) if input_tokens and cached_tokens is not None else None,
        "uncachedInputTokens": input_tokens - cached_tokens if None not in (input_tokens, cached_tokens) else None,
        "cacheablePrefixTokens": None,
        "reusablePrefixCoverage": None,
        "avoidableReprocessedTokens": None,
        "newInputTokens": None,
    }
    if previous is None or None in (input_tokens, cached_tokens, previous['inputTokens'], previous['outputTokens']):
        return values
    cacheable = min(
        input_tokens,
        int(previous["inputTokens"]) + int(previous["outputTokens"]),
    )
    values.update(
        {
            "cacheablePrefixTokens": cacheable,
            "reusablePrefixCoverage": (
                round(min(cached_tokens, cacheable) / cacheable, 4) if cacheable else None
            ),
            "avoidableReprocessedTokens": max(0, cacheable - cached_tokens),
            "newInputTokens": max(0, input_tokens - cacheable),
        }
    )
    return values


def _accepted_summaries_hit_cache(rows):
    accepted = [item for row in rows for item in row['acceptedSummaries']]
    return bool(accepted) and all(item.get('acceptedPrefix') and (item.get('cachedInputTokens') or 0) > 0
                                  for item in accepted)


def _uncached_attempt_tokens(attempts: list[TokenUsage]) -> int | None:
    # The final reply and accepted checkpoint describe attempts already in TokenUsage.
    if not any(item.purpose == 'chat' and item.status == 'completed' for item in attempts):
        return None
    total = 0
    for item in attempts:
        inputs, cached = item.input_tokens, item.cached_input_tokens
        if item.status == 'pending' or inputs is None or cached is None or not 0 <= cached <= inputs:
            return None
        total += inputs - cached
    return total


class SessionCacheEvaluator:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.user_id: UUID | None = None
        self.token: str | None = None
        self.model_id: UUID | None = None
        self.model_metadata: dict[str, Any] = {}
        self.reasoning_effort: str | None = None
        self.session_ids: list[UUID] = []
        self.client: httpx.AsyncClient | None = None

    async def prepare(self) -> None:
        async with AsyncSessionFactory() as db:
            user = await db.get(UserAccount, self.args.user_id)
            if user is None or not user.is_active or user.is_admin:
                raise RuntimeError("Select an active, non-admin evaluation account with --user-id.")
            self.user_id = user.id
            active_runs = await db.scalar(
                select(func.count(AgentRun.id))
                .join(ChatSession, ChatSession.id == AgentRun.session_id)
                .where(
                    ChatSession.user_id == user.id,
                    AgentRun.parent_run_id.is_(None),
                    AgentRun.status.in_(ACTIVE_RUN_STATUSES),
                )
            )
            if active_runs:
                raise RuntimeError("The selected user has an active agent run; retry when it is idle.")
            ai = await load_effective_ai(db, user.id)
            providers = {provider.id: provider for provider in ai.providers if provider.enabled}
            requested_model = self.args.model or DEFAULT_MODELS[self.args.adapter]
            candidates = [
                (model, provider)
                for model in ai.models
                if model.enabled
                and model.model_id == requested_model
                and (provider := providers.get(model.provider_id)) is not None
                and provider.adapter_type == self.args.adapter
            ]
            if len(candidates) != 1:
                raise RuntimeError(
                    f"Expected one enabled {self.args.adapter} model named "
                    f"{requested_model!r}, found {len(candidates)}."
                )
            model, provider = candidates[0]
            if self.args.media_rotation and not model.supports_image_input:
                raise RuntimeError('--media-rotation requires an image-input model.')
            self.media_limit = chat_media_limit(model)
            if self.args.media_rotation and self.args.history_turns < self.media_limit // 8 + 2:
                raise RuntimeError(f'Use at least --history-turns {self.media_limit // 8 + 2} for this media window.')
            if self.args.follow_up_transport:
                _, self.trigger = input_limits(model, await SettingsStore.load(db, AgentRuntimeSettings))
                if self.trigger < 50_000:
                    raise RuntimeError('Insufficient headroom for the synthetic replay scenario.')
                # The inventory is token dense. Leave room for schemas, results and background preparation.
                if self.args.history_batches is None:
                    self.args.history_batches = max(self.args.tool_rounds, self.trigger // 8_000)
            title_model = next(
                (
                    item
                    for item in ai.models
                    if item.id == (ai.title_generation_model_id or model.id)
                ),
                None,
            )
            self.model_id = model.id
            self.reasoning_effort = self.args.reasoning_effort or (
                "none" if provider.adapter_type == "lemonade" else None
            )
            self.model_metadata = {
                "modelId": model.model_id,
                "modelConfigId": str(model.id),
                "providerAdapter": provider.adapter_type,
                "trustLevel": effective_model_trust(provider, model).value,
                "pseudonymization": effective_model_pseudonymization(provider, model),
                "reasoningEffort": self.reasoning_effort or "model_default",
                "titleModelId": title_model.model_id if title_model is not None else None,
            }
            self.token, _expires_at = await create_login_session(db, user)
            await db.commit()
        config = get_runtime_config()
        self.client = httpx.AsyncClient(
            base_url=self.args.api_base.rstrip("/") + "/",
            cookies={config.session_cookie_name: self.token},
            timeout=httpx.Timeout(30),
        )
        await self._json("GET", "/auth/me")

    async def _json(
        self, method: str, path: str, *, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        assert self.client is not None
        response = await self.client.request(method, path.lstrip("/"), json=payload)
        if response.is_error:
            try:
                error = response.json().get("error", {})
                detail = error.get("code", "unknown")
            except (ValueError, AttributeError):
                detail = "invalid error response"
            raise RuntimeError(f"{method} {path} failed with HTTP {response.status_code}: {detail}")
        return response.json() if response.content else {}

    async def _wait_run(self, session_id: UUID, run_id: UUID) -> tuple[AgentRun, Message]:
        deadline = time.monotonic() + self.args.run_timeout
        while True:
            state = await self._json("GET", f"/sessions/{session_id}/runs/{run_id}")
            if state["status"] in TERMINAL_RUN_STATUSES:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Agent run {run_id} timed out.")
            await asyncio.sleep(0.2)
        async with AsyncSessionFactory() as db:
            run = await db.get(AgentRun, run_id)
            if run is None or run.status != "completed" or run.result_message_id is None:
                raise RuntimeError(f"Agent run {run_id} ended with {state['status']}.")
            message = await db.get(Message, run.result_message_id)
            if message is None:
                raise RuntimeError(f"Agent run {run_id} has no result message.")
            return run, message

    async def _wait_title(self, session_id: UUID) -> str:
        deadline = time.monotonic() + self.args.title_timeout
        while True:
            state = await self._json("GET", f"/sessions/{session_id}")
            status = state["titleGenerationStatus"]
            if status in TERMINAL_TITLE_STATUSES:
                return status
            if time.monotonic() >= deadline:
                return "timeout"
            await asyncio.sleep(0.2)

    async def _create_session(self, content: str, memory_mode: str) -> tuple[UUID, UUID]:
        assert self.model_id is not None
        defaults = await self._json(
            "POST", "/sessions/defaults", payload={"model_id": str(self.model_id), "memory_mode": memory_mode}
        )
        payload = {
            "content": content,
            "run_id": str(uuid4()),
            "model_id": str(self.model_id),
            "memory_mode": memory_mode,
            "web_search_policy": defaults["webSearchPolicy"],
            "preferred_execution_agent_id": defaults["preferredExecutionAgentId"],
            **(
                {"current_directory": defaults["currentDirectory"]}
                if defaults["preferredExecutionAgentId"] is not None
                else {}
            ),
        }
        if self.reasoning_effort is not None:
            payload["reasoning_effort"] = self.reasoning_effort
        response = await self._json("POST", "/sessions", payload=payload)
        session_id = UUID(response["session"]["id"])
        self.session_ids.append(session_id)
        return session_id, UUID(response["runId"])

    async def _send(self, session_id: UUID, content: str, *, images: range = range(0)) -> UUID:
        payload = {"content": content, "run_id": str(uuid4())}
        if images:
            from PIL import Image

            assert self.client is not None
            files = []
            for index in images:
                image = io.BytesIO()
                if index == self.media_limit + 1:
                    probe = Image.new('RGB', (128, 96), _IMAGE_HALVES[0])
                    probe.paste(_IMAGE_HALVES[1], (64, 0, 128, 96))
                else:
                    probe = Image.new('RGB', (128, 96), (index * 25 % 256, 64, 128))
                probe.save(image, format='PNG')
                files.append(('attachments', (f'probe-{index}.png', image.getvalue(), 'image/png')))
            upload = await self.client.post(f'sessions/{session_id}/messages/with-attachments',
                                            data={'payload': json.dumps(payload)}, files=files)
            upload.raise_for_status()
            return UUID(upload.json()['runId'])
        response = await self._json("POST", f"/sessions/{session_id}/messages", payload=payload)
        return UUID(response["runId"])

    async def _record(
        self,
        *,
        turn: int,
        phase: str,
        expected: str,
        session_id: UUID,
        run_id: UUID,
        started: float,
        previous: dict[str, Any] | None,
    ) -> dict[str, Any]:
        run, message = await self._wait_run(session_id, run_id)
        provider_data = message.provider_data or {}
        usage = provider_data.get("usage") if isinstance(provider_data.get("usage"), dict) else {}
        matoloop = (
            provider_data.get("_matoloop")
            if isinstance(provider_data.get("_matoloop"), dict)
            else {}
        )
        performance = (
            matoloop.get("performance")
            if isinstance(matoloop.get("performance"), dict)
            else {}
        )
        input_tokens = usage.get("input_tokens")
        output_tokens = usage.get("output_tokens")
        cached_tokens = usage.get("cached_input_tokens")
        cache_write_value = usage.get("cache_write_input_tokens")
        cache_write_tokens = int(cache_write_value) if isinstance(cache_write_value, int) else None
        cache = _cache_metrics(input_tokens, cached_tokens, previous)
        normalized_answer = message.content.strip().strip("`").strip()
        preparation = performance.get("contextPreparation") or {}
        quality = {}
        if phase == 'media_follow_up':
            parts = normalized_answer.split()
            quality = {
                'referenceRetained': parts[:1] == [_INVENTORY_REFERENCE],
                'latestImageMatched': tuple(parts[-2:]) == _IMAGE_HALVES,
            }
        return {
            "turn": turn,
            "phase": phase,
            "sessionId": str(session_id),
            "runId": str(run_id),
            "passed": normalized_answer == expected,
            **quality,
            "runTrustLevel": run.trust_level,
            "runPseudonymization": run.pseudonymization_enabled,
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cachedInputTokens": cached_tokens,
            "cacheWriteInputTokens": cache_write_tokens,
            **cache,
            "modelRequest": performance.get("modelRequest"),
            "cacheComparison": performance.get("cacheComparison"),
            "effectiveToolCount": performance.get("effectiveToolCount"),
            "offeredToolCount": performance.get("offeredToolCount"),
            "estimatedInputTokens": performance.get("estimatedInputTokens"),
            "inputTokenSource": performance.get("inputTokenSource"),
            "contextPreparationMs": performance.get("contextPreparationMs"),
            "historyLoadThreadCpuMs": preparation.get("historyLoadThreadCpuMs"),
            "projectionThreadCpuMs": preparation.get("projectionThreadCpuMs"),
            "backgroundCompaction": preparation.get("backgroundCompaction"),
            "timeToFirstSignalMs": performance.get("timeToFirstSignalMs"),
            "providerDurationMs": performance.get("providerDurationMs"),
            "elapsedSeconds": round(time.monotonic() - started, 3),
        }

    async def long_history(self):
        defaults = await self._json('POST', '/sessions/defaults', payload={'model_id': str(self.model_id)})
        computer = defaults['preferredExecutionAgentId']
        session = await self._json('POST', '/sessions', payload={'content': None, 'model_id': str(self.model_id),
            'memory_mode': 'disabled', 'preferred_execution_agent_id': computer,
            **({'current_directory': defaults['currentDirectory']} if computer else {}),
            **({'reasoning_effort': self.reasoning_effort} if self.reasoning_effort else {})})
        sid = UUID(session['session']['id'])
        self.session_ids.append(sid)
        await self._json('PATCH', f'/sessions/{sid}', payload={'title': 'Long synthetic cache check'})
        # Seed completed exchanges only; every measured follow-up goes through ordinary admission and transport.
        messages = []
        for i in range(self.args.history_batches or 34):
            name = 'shell_run'
            evidence = '\n'.join(f'Row {i}.{n}: rack {n % 9}, units {i+n}, checked.' for n in range(135))
            instruction = 'Inspect this synthetic inventory batch.'
            if i == 0 and self.args.media_rotation:
                instruction += f' Keep inventory reference {_INVENTORY_REFERENCE} for the final report, including across handoffs.'
            messages.extend([('user', {'content': instruction}),
                ('assistant', {'tool_calls': [{'id': f'call_{i}', 'name': name, 'arguments': {
                    'command': 'printf "synthetic inventory\\n"'}}]}),
                ('tool', {'content': json.dumps({'exitCode': 0, 'output': {'stdout': evidence}}),
                          'tool_call_id': f'call_{i}', 'provider_data': {'_matoloop': {
                              'toolName': name, 'contextPreviewCharacters': None}}}),
                ('assistant', {'content': 'Batch checked.'})])
        async with AsyncSessionFactory() as db:
            start = datetime.now(UTC) - timedelta(hours=1)
            records = [Message(id=uuid4(), session_id=sid, role=role, trust_level='public', created_at=start + timedelta(seconds=i),
                               **{'content': '', **fields}) for i, (role, fields) in enumerate(messages)]
            db.add_all(records)
            await db.commit()
        if self.args.tool_rounds:
            ids = [str(record.id) for record in records if record.role == 'tool'][-self.args.tool_rounds:]
            prompt = ("Test sequential retrieval. Read these tool result IDs in order, exactly one session_tool_result_read per model round. "
                      "Wait for each result before requesting the next. Use offset 4000. Do not run shell commands. "
                      "When all reads are complete reply only OK. IDs: " + ', '.join(ids))
            mode = self.args.follow_up_transport
            if mode:
                ledger = os.environ['MATO_LOOP_CACHE_EVAL_LEDGER']
                baseline = _send_count(ledger)
            started = time.monotonic()
            rid = await self._send(sid, prompt)
            row = await self._record(turn=1, phase='sequential_reads', expected='OK', session_id=sid, run_id=rid,
                                     started=started, previous=None)
            async with AsyncSessionFactory() as db:
                records = list(await db.scalars(select(Message).where(
                    Message.session_id == sid, Message.role.in_(('assistant', 'tool')),
                    Message.provider_data['_matoloop']['runId'].astext == str(rid),
                ).order_by(Message.created_at, Message.id)))
                if mode:
                    row['checkpoints'] = await db.scalar(select(func.count(ContextSummary.id)).where(ContextSummary.session_id == sid))
            call_rounds = [(record.provider_data['_matoloop']['performance']['modelRequest'], [
                (call['name'], call['arguments'].get('message_id')) for call in record.tool_calls
            ]) for record in records if record.role == 'assistant' and record.tool_calls]
            read_ids = []
            for record in records:
                if record.role != 'tool':
                    continue
                host = record.provider_data['_matoloop']
                if host.get('toolName') == 'session_tool_result_read' and not (record.error_code or host.get('errorCode')):
                    payload = json.loads(record.content)
                    if isinstance(payload, dict) and 'messageId' in payload:
                        read_ids.append(payload['messageId'])
            row['verifiedReads'] = len(read_ids)
            if mode:
                row['triggerTokens'] = self.trigger
                row['roundUsage'] = []
                for record in records:
                    if record.role != 'assistant':
                        continue
                    comparison = record.provider_data['_matoloop']['performance'].get('cacheComparison') or {}
                    if row['roundUsage']:
                        row['passed'] &= comparison.get('comparison') == 'append'
                    usage = {key: record.provider_data.get('usage', {}).get(key) for key in (
                        'input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens',
                    )}
                    row['roundUsage'].append({**usage, 'cacheComparison': comparison})
                row['passed'] &= not row['checkpoints'] and all(
                    record.provider_data['_matoloop'].get('performance', {}).get('contextPreparation', {}).get('backgroundCompaction') is None
                    for record in records if record.role == 'assistant'
                )
            row['passed'] &= (
                read_ids == ids
                and call_rounds == [(i, [('session_tool_result_read', id_)]) for i, id_ in enumerate(ids, 1)]
                and type(row['modelRequest']) is int and row['modelRequest'] == len(ids) + 1
                and type(row['inputTokens']) is int
                and (self.trigger // 5 <= row['inputTokens'] < self.trigger if mode else row['inputTokens'] >= 250_000)
            )
            if not mode or not row['passed']:
                return [row]
            if mode == 'reconnect':
                # The backend owns the sockets, not this CLI process. Let its idle timer expire.
                print('Waiting for the provider socket to expire.', flush=True)
                await asyncio.sleep(IDLE_TIMEOUT_SECONDS + 1)
            started = time.monotonic()
            follow_up = await self._send(sid, 'Reply with only OK. Do not call tools.')
            follow = await self._record(turn=2, phase=mode, expected='OK', session_id=sid, run_id=follow_up,
                                        started=started, previous=row)
            with closing(sqlite3.connect(f'file:{ledger}?mode=ro', uri=True)) as db:
                sends = [kind for (kind,) in db.execute(
                    'SELECT kind FROM sends WHERE rowid > ? AND provider = ? AND kind != ? ORDER BY rowid',
                    (baseline, _TRANSPORT_PROVIDERS[self.args.adapter], 'auxiliary'),
                )]
            expected = (['model'] * (len(ids) + 2) if mode == 'http' else
                        ['full'] + ['delta'] * len(ids) + ['full' if mode == 'reconnect' else 'delta'])
            follow['observedSends'] = sends
            async with AsyncSessionFactory() as db:
                follow['checkpoints'] = await db.scalar(select(func.count(ContextSummary.id)).where(ContextSummary.session_id == sid))
                follow['compactionRequests'] = await db.scalar(select(func.count(TokenUsage.id)).where(
                    TokenUsage.session_id == sid, TokenUsage.purpose == 'compaction'))
            follow['passed'] &= (sends == expected and follow['modelRequest'] == 1
                                 and not follow.get('backgroundCompaction')
                                 and not follow['checkpoints'] and not follow['compactionRequests']
                                 and (follow['cacheComparison'] or {}).get('comparison') == 'append')
            return [row, follow]
        rows = []
        turns = [('long_history', range(0))] * self.args.history_turns
        growth = min(2, len(turns) - 1)
        if self.args.media_rotation:
            probe = self.media_limit + 1
            fill = [('media_fill', range(i, i + 8)) for i in range(1, probe, 8)]
            turns[-len(fill) - 2:] = [*fill, ('media_rotation', range(probe, probe + 1)), ('media_follow_up', range(0))]
            growth = min(1, len(turns) - 3)  # Apply pressure before rotation.
        for i, (phase, images) in enumerate(turns):
            extra = 'inventory checks passed.\n' * 1600 if i == growth else ''
            prompt, expected = 'Reply with only OK. Do not call tools.', 'OK'
            if phase == 'media_follow_up':
                prompt = ('Reply with the exact inventory reference from the first batch, then the colors of the '
                          'left and right halves of the most recent image in lowercase English. '
                          'Use one line, single spaces, no punctuation or commentary. Do not call tools.')
                expected = ' '.join((_INVENTORY_REFERENCE, *_IMAGE_HALVES))
            started = time.monotonic()
            rid = await self._send(sid, extra + prompt, images=images)
            row = await self._record(turn=i+1, phase=phase, expected=expected, session_id=sid, run_id=rid,
                                     started=started, previous=rows[-1] if rows and phase != 'media_rotation' else None)
            async with AsyncSessionFactory() as db:
                active_run = await db.get(AgentRun, rid)
                row['executionAgentId'] = str(active_run.execution_agent_id) if active_run.execution_agent_id else None
                row['passed'] &= row['executionAgentId'] == computer
                summaries = list(await db.scalars(select(ContextSummary.content).where(ContextSummary.session_id == sid)
                                                 .order_by(ContextSummary.created_at, ContextSummary.id)))
                row['checkpoints'] = len(summaries)
                previous_checkpoints = rows[-1]['checkpoints'] if rows else 0
                if phase == 'long_history' and summaries:
                    row['phase'] = 'first_post_checkpoint' if len(summaries) > previous_checkpoints else 'warm_post_checkpoint'
                if phase == 'media_rotation':
                    comparison = row['cacheComparison'] or {}
                    row['passed'] &= (comparison.get('mediaEvictedCount') == self.media_limit // 2 or
                                      (comparison.get('reason') == 'media-rotation' and len(summaries) > previous_checkpoints))
                if phase == 'media_follow_up':
                    row['recallScope'] = 'post-checkpoint' if summaries else 'rotation-only'
                row['acceptedSummaries'] = [{key: header.get(key) for key in ('acceptedPrefix', 'cachedInputTokens')}
                    for content in summaries[previous_checkpoints:]
                    for header in [checkpoint_header(content)]]
            rows.append(row)
            print(json.dumps({k: row[k] for k in ('turn', 'inputTokens', 'cachedInputTokens', 'checkpoints', 'reusablePrefixCoverage')}), flush=True)
        # A background summary can finish on a later turn. Attribute it to the run that started it.
        deadline = time.monotonic() + self.args.run_timeout
        while True:
            async with AsyncSessionFactory() as db:
                usage = (await db.scalars(select(TokenUsage).where(
                    TokenUsage.session_id == sid, TokenUsage.purpose.in_(('chat', 'compaction')),
                ).order_by(TokenUsage.created_at, TokenUsage.id))).all()
            if not self.args.media_rotation or not any(item.status == 'pending' for item in usage) or time.monotonic() >= deadline:
                break
            await asyncio.sleep(1)
        for row in rows:
            attempts = [item for item in usage if str(item.run_id) == row['runId']]
            row['compactionUsage'] = [{
                'status': attempt.status, 'inputTokens': attempt.input_tokens,
                'cachedInputTokens': attempt.cached_input_tokens, 'outputTokens': attempt.output_tokens,
            } for attempt in attempts if attempt.purpose == 'compaction']
            if self.args.media_rotation:
                row['chatAttempts'] = sum(item.purpose == 'chat' for item in attempts)
                row['chatAndCompactionUncachedInputTokens'] = _uncached_attempt_tokens(attempts)
                row['passed'] &= row['chatAndCompactionUncachedInputTokens'] is not None
        return rows

    async def scenario(self, ledger: str):
        from PIL import Image

        from mato_loop_backend.settings.models import (
            BUILD_PROFILE_ID,
            GENERAL_PROFILE_ID,
            INTERACTIVE_PROFILE_ID,
            PLAN_PROFILE_ID,
            SYSADMIN_PROFILE_ID,
        )
        profiles = [BUILD_PROFILE_ID, GENERAL_PROFILE_ID, INTERACTIVE_PROFILE_ID, PLAN_PROFILE_ID, SYSADMIN_PROFILE_ID]
        # Euler tour of the five profiles: each directed switch exactly once.
        order = [0,1,2,3,4,0,2,4,1,3,0,3,1,4,2,0,4,3,2,1,0]
        defaults = await self._json('POST', '/sessions/defaults', payload={'model_id': str(self.model_id)})
        if not defaults['preferredExecutionAgentId']:
            raise RuntimeError('Select a paired default computer for the evaluation account.')
        session = await self._json('POST', '/sessions', payload={'content': None, 'model_id': str(self.model_id),
            **({'reasoning_effort': self.reasoning_effort} if self.reasoning_effort is not None else {}),
            'preferred_execution_agent_id': defaults['preferredExecutionAgentId'], 'current_directory': defaults['currentDirectory'],
            'agent_profile_id': str(profiles[0]), 'session_profile': {'agent_ids': list(map(str, profiles))}})
        sid = UUID(session['session']['id'])
        self.session_ids.append(sid)
        computers = (await self._json('GET', '/execution-agents'))['items']
        if len(computers) != 2 or not all(a['connected'] for a in computers):
            raise RuntimeError('Pair two dedicated computers, both connected, for this scenario.')
        other = next(a for a in computers if a['id'] != defaults['preferredExecutionAgentId'])
        records = []
        for i, index in enumerate(order):
            started = time.monotonic()
            rid = uuid4()
            prompt = (('integration checks passed.\n' * 1800) if not i else '') + 'Reply with only OK.'
            payload = {'content': prompt, 'run_id': str(rid), 'agent_profile_id': str(profiles[index])}
            if i == 1:
                image = io.BytesIO()
                Image.new('RGB', (128, 96), 'blue').save(image, format='PNG')
                payload['content'] = 'Reply only with the English color of this screenshot in lowercase.'
                response = await self.client.post(f'sessions/{sid}/messages/with-attachments',
                    data={'payload': json.dumps(payload)}, files={'attachments': ('probe.png', image.getvalue(), 'image/png')})
                response.raise_for_status()
            else:
                if i == 2:
                    payload['content'] = 'Repeat only the English color of the screenshot, in lowercase.'
                await self._json('POST', f'/sessions/{sid}/messages', payload=payload)
            row = await self._record(turn=i+1, phase='return_after_switch' if i else 'new_session',
                expected='blue' if i in (1, 2) else 'OK', session_id=sid, run_id=rid, started=started,
                previous=records[-1] if records else None)
            async with AsyncSessionFactory() as db:
                row['passed'] &= (await db.get(AgentRun, rid)).agent_profile_id == profiles[index]
            row['profileId'] = str(profiles[index])
            records.append(row)
            if not i:
                await self._wait_title(sid)
        await self._json('PATCH', f'/sessions/{sid}', payload={'preferred_execution_agent_id': other['id'],
                                                               'current_directory': other['homeDirectory']})
        for connected in (False, True):
            print(f"{'Reconnect' if connected else 'Disconnect'} test computer {other['id']} now.", flush=True)
            async with asyncio.timeout(self.args.run_timeout):
                while next(a for a in (await self._json('GET', '/execution-agents'))['items'] if a['id'] == other['id'])['connected'] != connected:
                    await asyncio.sleep(0.5)
            if not connected:
                offline_baseline = _send_count(ledger)
            rid = await self._send(sid, 'Read cache-marker.txt from the current computer directory using read. Reply only with its contents.')
            if not connected:
                async with asyncio.timeout(self.args.run_timeout):
                    while (await self._json('GET', f'/sessions/{sid}/runs/{rid}'))['status'] not in TERMINAL_RUN_STATUSES:
                        await asyncio.sleep(0.2)
                async with AsyncSessionFactory() as db:
                    run = await db.get(AgentRun, rid)
                    error_message = await db.get(Message, run.result_message_id) if run.result_message_id else None
                    if not error_message or error_message.error_code != 'session.computerOffline':
                        raise RuntimeError('Offline run did not fail closed.')
                if _send_count(ledger) != offline_baseline:
                    raise RuntimeError('Offline run consumed an upstream send.')
            else:
                _, message = await self._wait_run(sid, rid)
                from mato_loop_backend.agent.projection import tool_execution_binding
                async with AsyncSessionFactory() as db:
                    tools = await db.scalars(select(Message).where(Message.session_id == sid, Message.role == 'tool',
                        Message.provider_data['_matoloop']['runId'].astext == str(rid)))
                    if not any(tool_execution_binding(m).get('executionAgentId') == other['id'] and
                               m.provider_data['_matoloop'].get('toolName') == 'read' for m in tools):
                        raise RuntimeError('Read did not use the reconnected computer.')
                    attempt = await db.scalar(select(TokenUsage).where(TokenUsage.run_id == rid,
                        TokenUsage.purpose == 'chat').order_by(TokenUsage.created_at, TokenUsage.id).limit(1))
                    reads = attempt.cached_input_tokens if attempt else None
                    inputs = attempt.input_tokens if attempt else None
                    records.append({'runId': str(rid), 'phase': 'first_attempt_after_reconnect',
                                    'passed': message.content.strip() == self.args.marker,
                                    'inputTokens': inputs, 'cachedInputTokens': reads,
                                    **_cache_metrics(inputs, reads, records[-1])})
        return records

    async def cleanup(self) -> list[str]:
        failures = []
        if self.client is not None:
            for session_id in reversed(self.session_ids):
                try:
                    await self._json("DELETE", f"/sessions/{session_id}")
                except Exception as exc:
                    failures.append(f"{session_id}: {type(exc).__name__}")
            try:
                await self._json("POST", "/auth/logout")
                self.token = None
            except Exception:
                pass
            await self.client.aclose()
        if self.token is not None:
            async with AsyncSessionFactory() as db:
                await remove_login_session(db, self.token)
                await db.commit()
            self.token = None
        return failures


async def run(args: argparse.Namespace) -> int:
    evaluator = SessionCacheEvaluator(args)
    ledger = os.environ.get('MATO_LOOP_CACHE_EVAL_LEDGER')
    if not ledger or not Path(ledger).is_file() or args.api_base != 'http://backend:6020/api':
        raise RuntimeError('Run against the local dev backend with its cache-eval ledger enabled.')
    try:
        await evaluator.prepare()
        baseline = _send_count(ledger)
        rows = await evaluator.long_history() if args.long_history else await evaluator.scenario(ledger)
        warm = [row for previous, row in zip(rows, rows[1:], strict=False)
                if previous.get('checkpoints') == row.get('checkpoints') and row['phase'] != 'media_rotation']
        passed = all(row['passed'] for row in rows) and all((row['reusablePrefixCoverage'] or 0) >= 0.95 for row in warm)
        if args.long_history and not args.tool_rounds:
            passed &= max(row['inputTokens'] or 0 for row in rows) > 100_000
            if not args.media_rotation:
                passed &= _accepted_summaries_hit_cache(rows)
                passed &= any(row['phase'] == 'warm_post_checkpoint' for row in rows)
            passed &= all((row['cacheComparison'] or {}).get('comparison') == 'append' for row in warm)
    finally:
        failures = await evaluator.cleanup()
        await engine.dispose()
    with closing(sqlite3.connect(ledger)) as db:
        sends = list(db.execute('SELECT provider,kind,count(*) FROM sends GROUP BY provider,kind'))
        scenario_sends = dict(db.execute('SELECT kind,count(*) FROM sends WHERE rowid > ? GROUP BY kind', (baseline,)))
    Path(args.output).write_text(json.dumps({'passed': passed, 'model': evaluator.model_metadata, 'records': rows, 'campaignSends': sends,
                                            'scenarioSends': scenario_sends, 'cleanupFailures': failures}, indent=2) + '\n')
    return int(not passed or bool(failures))


def _send_count(path):
    with closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True)) as db:
        return db.execute('SELECT count(*) FROM sends').fetchone()[0]


def initialize(path, codex, copilot, *, compatible=0):
    Path(path).touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE budget(provider TEXT PRIMARY KEY, remaining INTEGER NOT NULL CHECK(remaining>=0))")
        db.execute("CREATE TABLE sends(provider TEXT, kind TEXT, size INTEGER)")
        db.executemany("INSERT INTO budget VALUES(?,?)", [("codex", codex), ("copilot", copilot), ("compatible", compatible)])


def reserve(path, provider, kind, size=None):
    # mode=rw: losing the ledger must stop sends, never reset the allowance.
    with closing(sqlite3.connect(f"file:{path}?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        remaining = db.execute("UPDATE budget SET remaining=remaining-1 WHERE provider=? AND remaining>0", (provider,))
        if remaining.rowcount != 1:
            raise RuntimeError(f"System eval upstream budget exhausted: {provider}")
        db.execute("INSERT INTO sends(provider,kind,size) VALUES(?,?,?)", (provider, kind, size))


def _upstream(host: str) -> str | None:
    if host in {"chatgpt.com", "auth.openai.com"}:
        return "codex"
    if host in {"api.github.com", "github.com"} or host.endswith(".githubcopilot.com"):
        return "copilot"
    return None


def install(path):
    import aiohttp
    import httpx

    http = httpx.AsyncHTTPTransport.handle_async_request
    if http.__module__ == __name__:
        return
    ws = aiohttp.ClientWebSocketResponse.send_json

    async def send(client, request):
        host = request.url.host
        provider = _upstream(host)
        if not provider and (host == os.environ.get("MATO_LOOP_CACHE_EVAL_COMPATIBLE_HOST") or request.url.path.endswith(("/responses", "/chat/completions"))):
            provider = "compatible"
        if provider:
            kind = "model" if request.url.path.endswith(("/responses", "/chat/completions")) else "auxiliary"
            reserve(path, provider, kind, len(request.content))
        return await http(client, request)

    async def send_json(socket, data, **kwargs):
        if isinstance(data, dict) and data.get("type") == "response.create":
            provider = _upstream(socket._response.url.host)
            if not provider:
                raise RuntimeError('Unknown Responses WebSocket destination in system eval')
            reserve(path, provider, "delta" if data.get("previous_response_id") else "full", len(json.dumps(data).encode()))
        return await ws(socket, data, **kwargs)

    httpx.AsyncHTTPTransport.handle_async_request = send
    aiohttp.ClientWebSocketResponse.send_json = send_json


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description="Evaluate provider caching across real MatoLoop sessions.")
    value.add_argument("--api-base", default="http://backend:6020/api")
    value.add_argument(
        "--adapter", choices=("lemonade", "openai-compatible", "openai-codex", "github-copilot", "anthropic"), default="lemonade"
    )
    value.add_argument("--model")
    value.add_argument(
        "--reasoning-effort", choices=tuple(effort.value for effort in ReasoningEffort)
    )
    value.add_argument("--user-id", required=True, type=UUID, help="Dedicated non-admin evaluation account")
    value.add_argument('--run-timeout', type=float, default=180)
    value.add_argument('--title-timeout', type=float, default=60)
    value.add_argument('--output', default='/workspace/data/session-cache.json')
    value.add_argument('--marker', help='Expected contents of cache-marker.txt on the second test computer')
    value.add_argument('--long-history', action='store_true', help='Measure repeated turns near the compaction boundary')
    value.add_argument('--media-rotation', action='store_true',
                       help='Fill the chat media window in batches of eight, then send one more image and a text follow-up')
    value.add_argument('--tool-rounds', type=int, default=0, choices=range(16), help='Use a single long-history run with sequential synthetic result reads instead of checkpoint turns')
    value.add_argument('--follow-up-transport', choices=('delta', 'reconnect', 'http'),
                       help='Verify one follow-up after tool rounds; use http for Chat Completions')
    value.add_argument('--history-batches', type=int, help='Synthetic exchanges (default: model-relative for transport checks, otherwise 34)')
    value.add_argument('--history-turns', type=int, default=5, choices=range(2, 11),
                       help='Measured --long-history turns (media rotation needs one per batch plus two)')
    return value


def main() -> None:
    argument_parser = parser()
    args = argument_parser.parse_args()
    if args.history_batches is not None and args.history_batches < 1:
        argument_parser.error('--history-batches must be positive')
    if args.media_rotation and (not args.long_history or args.tool_rounds or args.history_turns < 3):
        argument_parser.error('--media-rotation requires --long-history with at least three turns and no --tool-rounds')
    if args.tool_rounds and (not args.long_history or (args.history_batches is not None and args.history_batches < args.tool_rounds)):
        argument_parser.error('--tool-rounds requires --long-history with at least as many history batches')
    if args.follow_up_transport and (not args.tool_rounds or args.adapter not in _TRANSPORT_PROVIDERS
                                     or (args.adapter == 'openai-compatible' and args.follow_up_transport != 'http')):
        argument_parser.error('--follow-up-transport requires --tool-rounds and Codex, Copilot or openai-compatible (http only)')
    if not args.model and args.adapter not in DEFAULT_MODELS:
        argument_parser.error(f"--model is required for --adapter {args.adapter}")
    if not args.marker and not args.long_history:
        argument_parser.error('--marker is required')
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()

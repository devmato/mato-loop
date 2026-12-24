import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from mato_loop_backend.agent import session_execution
from mato_loop_backend.agent.context import (
    ContextManager,
    ContextObservations,
    _model_order,
    freeze_turn_context,
)
from mato_loop_backend.agent.interaction_context import (
    existing_action,
    interaction_context,
    run_records,
)
from mato_loop_backend.agent.projection import ContextProjection
from mato_loop_backend.models import (
    AgentRun,
    ApprovalRequest,
    ChatSession,
    Message,
    QuestionRequest,
)


async def test_review_runs_while_waiting_but_resolution_cannot_execute_concurrently():
    session_id, first, second = (uuid4() for _ in range(3))
    waiting, resolved, resumed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def original():
        await session_execution.acquire(first, session_id)
        try:
            async with session_execution.interaction_wait(first):
                waiting.set()
                await resolved.wait()
            resumed.set()
        finally:
            session_execution.release(first)

    task = asyncio.create_task(original())
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        assert first in session_execution.parked_runs()
        await asyncio.wait_for(session_execution.acquire(second, session_id), 1)
        resolved.set()
        await asyncio.sleep(0)
        assert not resumed.is_set()
        session_execution.release(second)
        await asyncio.wait_for(task, 1)
        assert resumed.is_set() and first not in session_execution.parked_runs()
    finally:
        session_execution.release(second)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_pending_requests_are_context_not_interrupted_tool_execution():
    session = ChatSession(id=uuid4(), user_id=uuid4())
    run = AgentRun(id=uuid4(), session_id=session.id, trust_level="public")
    pending = ApprovalRequest(id=uuid4(), run_id=uuid4(), title="Move event", summary="Tuesday to Wednesday",
                              status="pending", payload={"toolCallId": "move"})
    question = QuestionRequest(id=uuid4(), run_id=pending.run_id, tool_call_id="secret", status="pending",
                               questions=[{"type": "password", "question": "Protected prompt"}])
    call = Message(id=uuid4(), role="assistant", content="", tool_calls=[
        {"id": "done", "name": "calendar_query_events", "arguments": {}},
        {"id": "move", "name": "calendar_update_event", "arguments": {}},
        {"id": "not_started", "name": "calendar_update_event", "arguments": {}},
    ], provider_data={"_matoloop": {"runId": str(pending.run_id)}})
    result = Message(id=uuid4(), role="tool", tool_call_id="done", content='{"count":2}', trust_level="public",
                     provider_data={"_matoloop": {"runId": str(pending.run_id)}})
    db = AsyncMock()
    db.scalars.side_effect = [MagicMock(all=lambda: [pending]), MagicMock(all=lambda: [question]),
                             MagicMock(all=lambda: [pending.run_id])]
    view, context = await interaction_context(db, session, run, [call, result])
    assert "Move event" in context and "Protected prompt" not in context
    assert len(view[0].tool_calls) == 1 and len(call.tool_calls) == 3
    projected = ContextManager.project_fixture("System", view)
    assert "count" in str(projected) and "tool.executionInterrupted" not in str(projected)
    assert all("agent_runs.trust_level" not in str(query.args[0]) for query in db.scalars.await_args_list[:2])


def test_resumed_review_retains_original_turn_and_real_crossed_tool_result():
    from mato_loop_backend.providers.openai_compatible import _responses_input

    first, second = uuid4(), uuid4()
    user = Message(id=uuid4(), role="user", content="Original", provider_data={"_matoloop": {"requestId": str(first)}})
    call = Message(id=uuid4(), role="assistant", content="", tool_calls=[{"id": "move", "name": "calendar_update_event", "arguments": {}}], provider_data={"_matoloop": {"runId": str(first)}})
    other = Message(id=uuid4(), role="user", content="Next review", provider_data={"_matoloop": {"requestId": str(second)}})
    response = Message(id=uuid4(), role="assistant", content="Review done", provider_data={"_matoloop": {"runId": str(second)}})
    result = Message(id=uuid4(), role="tool", tool_call_id="move", content=json.dumps({"success": True}), trust_level="public", provider_data={"_matoloop": {"runId": str(first)}})
    response.tool_calls = [{"id": "review", "name": "read", "arguments": {}}]
    records = [user, call, other, response, result]
    run = AgentRun(id=first, input_message_id=user.id)

    def wire(view):
        return _responses_input(ContextManager.project_fixture("System", view))

    # The second run sends its request while the first is waiting, then waits itself.
    review = AgentRun(id=second, input_message_id=other.id)
    pending = run_records([user, call, other], review, other_runs={str(first)})
    review_prefix = wire(pending)
    assert call not in pending and "Next review" in str(review_prefix)
    freeze_turn_context(pending, ContextProjection([], 0, 0), canonical_records=[user, call, other])

    before = run_records(records, run)
    freeze_turn_context(before, ContextProjection([], 0, 0), canonical_records=records)
    prefix = wire(before)
    scoped = ContextManager.project_fixture("System", before, observations=ContextObservations(destination={"route": "test"}))
    assert "belong to parallel runs" in scoped[-1]["content"]
    assert response not in before and "Next review" in str(prefix) and "success" in str(prefix)
    assert "tool.executionInterrupted" not in str(prefix)
    records.append(Message(id=uuid4(), role="tool", tool_call_id="review", content="Review evidence",
                           provider_data=response.provider_data, trust_level="public"))
    after = wire(run_records(records, run))
    assert after[:len(prefix)] == prefix and "Review evidence" in str(after[len(prefix):])

    resumed = wire(run_records(records, review))
    assert resumed[:len(review_prefix)] == review_prefix and "success" in str(resumed[len(review_prefix):])
    reloaded = [Message(**{col.key: getattr(row, col.key) for col in row.__table__.columns}) for row in records]
    next_turn = Message(id=uuid4(), role="user", content="Continue")
    following = wire(run_records([*reloaded, next_turn], AgentRun(id=uuid4(), input_message_id=next_turn.id)))
    assert following[:len(after)] == after == resumed


@pytest.mark.parametrize("metadata", [{"voice": True}, {"source": {"type": "sessionHandoff", "noteOnly": True}}])
def test_background_addition_does_not_change_the_executing_tasks_serialized_turn(metadata):
    from mato_loop_backend.providers.openai_compatible import _responses_input

    run_id = uuid4()
    user = Message(id=uuid4(), role="user", content="Search the web.", trust_level="public")
    call = Message(id=uuid4(), role="assistant", content="", trust_level="public",
                   tool_calls=[{"id": "search", "name": "webfetch", "arguments": {"url": "https://example.com"}}],
                   provider_data={"_matoloop": {"runId": str(run_id)}})
    result = Message(id=uuid4(), role="tool", tool_call_id="search", content="Search result", trust_level="public",
                     provider_data={"_matoloop": {"runId": str(run_id)}})
    background = Message(id=uuid4(), role="user", content="A different conversational topic.",
                         provider_data={"_matoloop": metadata}, trust_level="public")
    run = AgentRun(id=run_id, input_message_id=user.id)

    def serialized(records):
        view = run_records(records, run)
        messages = ContextManager.project_fixture("System", view)
        return json.dumps(_responses_input(messages), sort_keys=True)

    before = serialized([user, call, result])
    persisted = [Message(**{column.key: getattr(item, column.key) for column in item.__table__.columns})
                 for item in (user, call, background, result)]
    assert serialized(persisted) == serialized([user, call, background, result]) == before


def test_hidden_turn_does_not_authorize_an_unbound_legacy_result():
    user = Message(id=uuid4(), role="user", content="Inspect")
    call = Message(id=uuid4(), role="assistant", content="", tool_calls=[{"id": "read", "name": "read", "arguments": {}}])
    other = Message(id=uuid4(), role="user", content="Voice", provider_data={"_matoloop": {"voice": True}})
    result = Message(id=uuid4(), role="tool", tool_call_id="read", content="Unverified result")
    records = [user, call, other, result]
    view = run_records(records, AgentRun(id=uuid4(), input_message_id=user.id))
    history = ContextManager.select_history(view, records, None)
    projected = ContextManager.project_fixture("System", history.ordered)
    assert "Unverified result" not in str(projected) and "tool.executionInterrupted" in str(projected)


@pytest.mark.parametrize("same_run", [False, True])
def test_model_order_pairs_reused_call_ids_by_run_and_batch(same_run):
    first, second = str(uuid4()), str(uuid4())
    if same_run:
        second = first

    def message(role, run_id, content):
        return Message(id=uuid4(), role=role, content=content, tool_call_id="reused" if role == "tool" else None,
                       tool_calls=[{"id": "reused", "name": "read", "arguments": {}}] if role == "assistant" else None,
                       provider_data={"_matoloop": {"runId": run_id}})

    call = message("assistant", first, "first call")
    result = message("tool", first, "first result")
    next_call = message("assistant", second, "second call")
    next_result = message("tool", second, "second result")
    user = Message(id=uuid4(), role="user", content="Review")
    records = [call, user, result, next_call, next_result] if same_run else [call, next_call, user, next_result, result]

    assert [item.content for item in _model_order(records)] == (
        ["first call", "first result", "Review", "second call", "second result"] if same_run else
        ["first call", "first result", "second call", "second result", "Review"]
    )


@pytest.mark.parametrize("kind", ["approval", "question", None])
async def test_pending_call_ids_do_not_hide_completed_other_batches(kind):
    session = ChatSession(id=uuid4(), user_id=uuid4())
    run = AgentRun(id=uuid4(), trust_level="private")
    waiting = uuid4()
    records = []
    for owner in (waiting, run.id, waiting):
        records.append(Message(id=uuid4(), role="assistant", tool_calls=[{"id": "reused"}],
                               provider_data={"_matoloop": {"runId": str(owner)}}))
        if len(records) < 4:
            records.append(Message(id=uuid4(), role="tool", tool_call_id="reused",
                                   provider_data={"_matoloop": {"runId": str(owner)}}))
    request = (ApprovalRequest(id=uuid4(), run_id=waiting, payload={"toolCallId": "reused"},
                               title="Pending", summary="Pending", status="pending") if kind == "approval" else
               QuestionRequest(id=uuid4(), run_id=waiting, tool_call_id="reused", questions=[], status="pending"))
    db = AsyncMock()
    db.scalars.side_effect = [MagicMock(all=lambda: [request] if kind == "approval" else []),
                             MagicMock(all=lambda: [request] if kind == "question" else []),
                             MagicMock(all=lambda: [waiting])]

    view, _ = await interaction_context(db, session, run, records)

    assert [len(item.tool_calls) for item in view if item.role == "assistant"] == [1, 1, 0]


async def test_cancel_parked_review_does_not_wait_for_executing_review():
    session_id, first, second = (uuid4() for _ in range(3))
    waiting = asyncio.Event()

    async def original():
        await session_execution.acquire(first, session_id)
        try:
            async with session_execution.interaction_wait(first):
                waiting.set()
                await asyncio.Event().wait()
        finally:
            session_execution.release(first)

    task = asyncio.create_task(original())
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        await session_execution.acquire(second, session_id)
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
        assert first not in session_execution.parked_runs()
    finally:
        session_execution.release(second)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("status,changed", [("pending", False), ("approved", False), ("pending", True)])
async def test_existing_active_action_is_not_repeated_after_grant_resolution(status, changed):
    from mato_loop_backend.agent.run_support import _run_action_scope
    from mato_loop_backend.permissions.policy import PermissionRequest
    from mato_loop_backend.providers.base import ToolCall

    call = ToolCall("new", "calendar_update_event", {"event_id": "event", "start": "14:00"})
    permission = PermissionRequest(capability="calendar.write", resource_type="event", resource_scope="event",
                                   action_kind="update", risk_level="medium", title="Update", summary="Update")
    request = ApprovalRequest(id=uuid4(), status=status, payload={
        "tool": call.name, "arguments": call.arguments,
        "runActionScope": "changed-binding" if changed else _run_action_scope(permission, call),
    })
    db = AsyncMock()
    db.scalars.return_value = MagicMock(all=lambda: [request])
    assert await existing_action(db, ChatSession(id=uuid4(), user_id=uuid4()), AgentRun(id=uuid4()),
                                 call, permission) is (None if changed else request)


async def test_database_pairing_preserves_hidden_barriers_and_reused_approval_ids(request):
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires the migrated development PostgreSQL database")
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from mato_loop_backend.agent.run_support import _run_action_scope
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.config import get_runtime_config
    from mato_loop_backend.models import UserAccount
    from mato_loop_backend.permissions.policy import PermissionRequest
    from mato_loop_backend.providers.base import ToolCall

    engine = create_async_engine(get_runtime_config().database_url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as db:
            owner = UserAccount(username=f"interaction-{uuid4().hex}")
            db.add(owner)
            await db.flush()
            session = ChatSession(user_id=owner.id)
            db.add(session)
            await db.flush()
            waiting = AgentRun(session_id=session.id, status="waiting_approval")
            db.add(waiting)
            await db.flush()
            start = datetime.now(UTC)
            host = {"_matoloop": {"runId": str(waiting.id)}}
            call = ToolCall("x", "calendar_update_event", {"event_id": "event"})
            calls = [{"id": call.id, "name": call.name, "arguments": call.arguments}]

            def add(index, role, **fields):
                db.add(Message(session_id=session.id, role=role, created_at=start + timedelta(seconds=index), **fields))

            add(0, "assistant", tool_calls=calls)
            add(1, "assistant", provider_data={"_matoloop": {"projectDirectoryNotice": True}})
            add(2, "tool", tool_call_id="x", content="Unverified result")
            add(3, "assistant", tool_calls=calls, provider_data=host)
            add(4, "tool", tool_call_id="x", content="Earlier result", provider_data=host)
            add(5, "assistant", content="Checking the move", tool_calls=calls, provider_data=host)
            permission = PermissionRequest(capability="calendar.write", resource_type="event", resource_scope="event",
                                           action_kind="update", risk_level="medium", title="Update", summary="Update")
            approval = ApprovalRequest(user_id=owner.id, session_id=session.id, run_id=waiting.id, status="approved",
                                       capability=permission.capability, resource_type="event", resource_scope="event",
                                       action_kind="update", title="Update", summary="Update", resolved_at=start + timedelta(seconds=6),
                                       payload={"toolCallId": "x", "tool": call.name, "arguments": call.arguments,
                                                "runActionScope": _run_action_scope(permission, call)})
            db.add(approval)
            await db.flush()
            rows = await AgentRuntime._records(db, session.id, for_context=True)
            rows = await AgentRuntime._records(db, session.id, for_context=True, previous=rows)
            projected = str(ContextManager.project_fixture("System", rows))
            assert len(rows) == 5 and "Unverified result" not in projected and "Earlier result" in projected
            other = AgentRun(id=uuid4())
            assert await existing_action(db, session, other, call, permission) is approval
            db.expire(rows[-1], ["content"])
            review, _ = await interaction_context(db, session, other, rows)
            assert (review[-1].content, review[-1].tool_calls) == ("Checking the move", [])
            add(7, "tool", tool_call_id="x", provider_data=host)
            await db.flush()
            assert await existing_action(db, session, other, call, permission) is None
    finally:
        await engine.dispose()


@pytest.mark.parametrize("kind", ["approval", "question"])
@pytest.mark.parametrize("automation", [False, True])
async def test_live_request_keeps_its_waiter_across_another_run(monkeypatch, kind, automation):
    from mato_loop_backend.agent.runtime import AgentRuntime
    from mato_loop_backend.events import run_events
    from mato_loop_backend.notifications import NotificationService
    from mato_loop_backend.permissions.coordinator import approval_coordinator, question_coordinator
    from mato_loop_backend.permissions.policy import PermissionRequest
    from mato_loop_backend.providers.base import ToolCall
    from mato_loop_backend.tools.arguments import QuestionArguments

    session = ChatSession(id=uuid4(), user_id=uuid4())
    run = AgentRun(id=uuid4(), session_id=session.id, automation_origin=automation, trust_level="private")
    db = AsyncMock()
    db.scalars.return_value = MagicMock(all=lambda: [])
    db.add.side_effect = lambda request: setattr(request, "id", uuid4())
    monkeypatch.setattr(run_events, "publish", AsyncMock())
    monkeypatch.setattr(NotificationService, f"create_for_{kind}", AsyncMock(return_value=None))
    coordinator = approval_coordinator if kind == "approval" else question_coordinator
    await session_execution.acquire(run.id, session.id)
    call = ToolCall("original-call", kind, {})
    if kind == "approval":
        operation = AgentRuntime._request_approval(db, run, session, call, PermissionRequest(
            capability="network.fetch", resource_type="url", resource_scope="https://example.org",
            action_kind="fetch", risk_level="low", title="Read", summary="Read"))
    else:
        operation = AgentRuntime._request_question(db, run, session, call, QuestionArguments(questions=[{
            "id": "choice", "type": "free_text", "header": "Choice", "question": "When?",
        }]))
    task = asyncio.create_task(operation)
    other = uuid4()
    try:
        for _ in range(30):
            if run.id in session_execution.parked_runs():
                break
            await asyncio.sleep(0)
        request = db.add.call_args.args[0]
        await asyncio.wait_for(session_execution.acquire(other, session.id), 1)
        assert coordinator.is_waiting(request.id)
        assert coordinator.resolve(request.id, "allow_once" if kind == "approval" else {"choice": ["tomorrow"]})
        await asyncio.sleep(0)
        assert not task.done()
        session_execution.release(other)
        await asyncio.wait_for(task, 1)
        assert request.status != "expired" and db.add.call_count == 1
    finally:
        session_execution.release(other)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        session_execution.release(run.id)

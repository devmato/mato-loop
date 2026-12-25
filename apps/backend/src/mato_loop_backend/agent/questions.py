from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

import mato_loop_backend.agent.run_support as agent_run_support
from mato_loop_backend.agent.activity import run_activity_label
from mato_loop_backend.agent.run_timing import run_timing_payload, transition_run_status
from mato_loop_backend.agent.subagents import (
    parent_run_for_child,
    permission_origin,
    provenance,
    wait_for_parent_instruction,
)
from mato_loop_backend.events import run_events
from mato_loop_backend.messaging.questions import enqueue_question_prompt
from mato_loop_backend.models import AgentRun, ChatSession, Message, QuestionRequest
from mato_loop_backend.notifications import NotificationService
from mato_loop_backend.permissions.coordinator import question_coordinator
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.tools.arguments import (
    ProtectedQuestionResolution,
    QuestionArguments,
    QuestionItem,
    QuestionOption,
    QuestionRequestArguments,
)
from mato_loop_backend.tools.contracts import ToolCallSuperseded


async def request_host_choice(
    cls, db: AsyncSession, run: AgentRun, session: ChatSession, *,
    key: str, header: str, question: str, options: dict[str, QuestionOption],
) -> str | None:
    """Return a host action only for an explicit choice on this request."""
    item = QuestionItem(id=key, type="single_choice", header=header, question=question,
                        options=list(options.values()), allow_custom=False)
    try:
        answers = await request_question(cls, db, run, session, None, QuestionArguments(questions=[item]))
    except ToolCallSuperseded:
        return None
    if isinstance(answers, dict):
        return next((action for action, option in options.items() if answers.get(key) == [option.label]), None)
    return None


async def request_question(
    cls,
    db: AsyncSession,
    run: AgentRun,
    chat_session: ChatSession,
    call: ToolCall | None,
    questions: QuestionRequestArguments,
) -> (
    dict[str, list[str]]
    | ProtectedQuestionResolution
    | Literal["rejected"]
    | None
):
    origin = await permission_origin(db, chat_session)
    run_id = run.id
    parent_run_id = parent_run_for_child(run_id)
    if isinstance(questions, QuestionArguments) and chat_session.parent_session_id is not None and parent_run_id is not None:
        parent_task = cls._tasks.get(parent_run_id)
        if parent_task is not None and not parent_task.done():
            if run_id not in cls._pending_continuations:
                transition_run_status(run, "waiting_input")
                await db.commit()
                await run_events.publish(run_id, {"type": "run.timing", "runId": str(run_id), **run_timing_payload(run)})
                await agent_run_support._publish_run_phase(
                    run_id, "waiting_input", activityLabel="Wartet auf Anweisung des Hauptagenten",
                )
                await wait_for_parent_instruction(cls, parent_run_id, run_id, questions)
            # The answer arrives as a normal task continuation, not a user resolution.
            raise ToolCallSuperseded

    from mato_loop_backend.agent.session_execution import has_other_runs

    if chat_session.parent_session_id is None and has_other_runs(run.id, chat_session.id):
        from sqlalchemy import select

        pending = (await db.scalars(select(QuestionRequest).where(
            QuestionRequest.session_id == origin.id, QuestionRequest.run_id != run.id,
            QuestionRequest.status == "pending",
        ))).all()
        if any(item.questions == questions.model_dump(mode="json")["questions"] for item in pending):
            raise ToolCallSuperseded
    request = QuestionRequest(
        session_id=origin.id,
        run_id=run.id,
        tool_call_id=call.id if call is not None else f"host:{uuid4()}",
        questions=questions.model_dump(mode="json")["questions"],
    )
    db.add(request)
    transition_run_status(run, "waiting_input")
    await db.flush()
    notification_id = await NotificationService.create_for_question(db, request)
    input_message = await db.get(Message, run.input_message_id) if run.input_message_id else None
    if (isinstance(questions, QuestionArguments) and input_message is not None
            and input_message.source_type == "endpoint" and input_message.source_endpoint_id is not None):
        await enqueue_question_prompt(db, request)
    ios_session = await NotificationService.request_ios_session(db, origin.id, input_message, parent_run_id)
    question_id = request.id
    waiter = question_coordinator.register(question_id)
    # Look up the current owner after the awaits in the user-facing path.
    parent_run_id = parent_run_for_child(run_id)
    cls._waiting_interactions[run_id] = (parent_run_id, waiter)
    if run_id in cls._pending_continuations:
        waiter.set_result("superseded")
    elif parent_run_id in cls._pending_continuations and parent_run_id not in cls._voice_continuations:
        cls._instruction_waits.setdefault(run_id, asyncio.Event())
        waiter.set_result("superseded")
    try:
        await db.commit()
        await run_events.publish(
            run.id,
            {"type": "run.timing", "runId": str(run.id), **run_timing_payload(run)},
        )
        await run_events.publish(
            run.id,
            {
                "type": "question.created",
                "question": {
                    **agent_run_support.question_payload(request),
                    **({"payload": provenance(chat_session)} if chat_session.parent_session_id is not None else {}),
                },
                "activityLabel": run_activity_label("waiting_input"),
            },
        )
        await NotificationService.deliver_request_after_commit(origin.user_id, question_id, notification_id,
                                                               ios_session=ios_session)
        from mato_loop_backend.agent.session_execution import interaction_wait

        async with interaction_wait(run_id):
            answers = await asyncio.shield(waiter)
    except asyncio.CancelledError:
        await db.rollback()
        current = await db.get(QuestionRequest, question_id)
        if current is not None and current.status == "pending":
            current.status = "expired"
            await db.commit()
            await run_events.publish(run_id, {"type": "question.expired", "questionId": str(question_id)})
        raise
    finally:
        cls._waiting_interactions.pop(run_id, None)
        question_coordinator.discard(question_id)
    await db.refresh(request, with_for_update=True)
    paused = run_id in cls._instruction_waits
    superseded = answers == "superseded" or run_id in cls._pending_continuations or paused
    if superseded and request.status == "pending":
        request.status = "expired"
        request.answered_at = datetime.now(UTC)
    transition_run_status(run, "waiting_input" if paused else "running")
    await db.commit()
    if superseded:
        await run_events.publish(run_id, {"type": "question.expired", "questionId": str(question_id)})
    if paused:
        await agent_run_support._publish_run_phase(run_id, "waiting_input", activityLabel="Wartet auf Anweisung des Hauptagenten")
    await run_events.publish(
        run.id, {"type": "run.timing", "runId": str(run.id), **run_timing_payload(run)}
    )
    if superseded:
        raise ToolCallSuperseded
    return answers

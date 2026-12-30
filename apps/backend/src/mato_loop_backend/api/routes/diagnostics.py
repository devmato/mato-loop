from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from mato_loop_backend import __version__
from mato_loop_backend.diagnostics.performance import FrontendKind, PerformanceVariant
from mato_loop_backend.diagnostics.service import schedule_frontend_diagnostics
from mato_loop_backend.models import DiagnosticEvent, UserAccount
from mato_loop_backend.security import require_admin

router = APIRouter(prefix="/diagnostics")
_minute = -1
_batches: Counter[UUID] = Counter()
_batch_count = 0


class FrontendSampleFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_ms: float = Field(alias="durationMs", ge=0, le=120_000, strict=True)
    age_ms: float = Field(0, alias="ageMs", ge=0, le=120_000, strict=True)
    session_id: UUID | None = Field(None, alias="sessionId")
    action_id: UUID | None = Field(None, alias="actionId")
    correlation_id: UUID | None = Field(None, alias="correlationId")
    variant: PerformanceVariant | None = None
    request_count: int | None = Field(None, alias="requestCount", ge=0, le=100, strict=True)
    front_version: str | None = Field(
        None, alias="frontVersion", max_length=50,
        pattern=r"^(?:[0-9a-f]{40}|\d{4}-\d{2}-\d{2}-[0-9a-f]{8,40}|\d+\.\d+\.\d+|dev)$",
    )


class FrontendSample(FrontendSampleFields):
    kind: FrontendKind


class SessionLoadSample(FrontendSampleFields):
    # Lifecycle events are not latency samples for get_performance_summary.
    kind: Literal["sessionLoad"]
    phase: Literal["request", "verification", "history", "position"]
    outcome: Literal["slow", "timeout", "failed", "cancelled", "recovered"]


class FrontendSamples(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_id: UUID = Field(alias="ownerId")
    events: list[Annotated[FrontendSample | SessionLoadSample, Field(discriminator="kind")]] = Field(
        min_length=1, max_length=20,
    )


def _reserve_batch(user_id: UUID) -> bool:
    global _minute, _batch_count
    minute = int(monotonic() // 60)
    if minute != _minute:
        _minute = minute
        _batch_count = 0
        _batches.clear()
    if _batch_count >= 24 or _batches[user_id] >= 6:
        return False
    _batch_count += 1
    _batches[user_id] += 1
    return True


@router.post("/frontend", status_code=204)
async def ingest_frontend_samples(
    batch: FrontendSamples, user: Annotated[UserAccount, Depends(require_admin)],
) -> Response:
    if user.debug_token_hash is None or batch.owner_id != user.id:
        return Response(status_code=403)
    if not _reserve_batch(user.id):
        return Response(status_code=429)
    now = datetime.now(UTC)
    events = []
    for sample in batch.events:
        payload = sample.model_dump(
            mode="json", by_alias=True, exclude_none=True,
            exclude={"kind", "age_ms", "session_id", "correlation_id"},
        )
        payload["version"] = __version__
        events.append(DiagnosticEvent(
            user_id=user.id, session_id=sample.session_id,
            event_type=f"frontend.{sample.kind}", component="frontend", payload=payload,
            correlation_id=str(sample.correlation_id) if sample.correlation_id else None,
            created_at=now - timedelta(milliseconds=sample.age_ms),
        ))
    schedule_frontend_diagnostics(user.id, events)
    return Response(status_code=204)

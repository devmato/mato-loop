"""Checkpoint storage and versioned, two-stage loading for live chat."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from uuid import UUID, uuid4

from sqlalchemy import (
    ARRAY,
    Boolean,
    String,
    any_,
    case,
    cast,
    func,
    literal_column,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, aggregate_order_by, array
from sqlalchemy.orm import defer, selectinload

from mato_loop_backend.agent.interaction_context import PairedRecords, ToolPairs
from mato_loop_backend.models import ContextSummary, Message

_ORDER = Message.created_at, Message.id
_HOST = Message.provider_data["_matoloop"]
_VISIBLE = Message.error_code.is_(None) & _HOST["projectDirectoryNotice"].as_boolean().is_distinct_from(True)
_VERSION = literal_column("messages.xmin::text || ':' || messages.ctid::text", String).label("row_version")


def latest_checkpoint(session_id: UUID):
    return (select(ContextSummary).where(ContextSummary.session_id == session_id)
            .order_by(ContextSummary.created_at.desc(), ContextSummary.id.desc()).limit(1))


@dataclass(frozen=True, slots=True)
class HistoryWindow:
    checkpoint_id: UUID
    through: UUID
    generation: str
    count: int
    positions: dict[UUID, int]
    owners: dict[UUID, UUID]
    tail: tuple[str, str | None] | None

    @classmethod
    def restore(cls, checkpoint, through, data):
        if (not isinstance(data, dict) or data.get("v") != 1 or data.get("checkpoint") != str(checkpoint)
                or data.get("through") != str(through)
                or not isinstance(data.get("generation"), str)):
            return None
        try:
            positions = {UUID(key): index for key, index in data["refs"]}
            owners = {UUID(key): UUID(owner) for key, owner in data["owners"].items()}
            count = data["count"]
            tail = data.get("tail")
            if tail is not None and (not isinstance(tail, list) or len(tail) != 2 or UUID(tail[0]) not in positions
                                     or not isinstance(tail[1], str | None)):
                return None
            if (type(count) is int and count > 0 and len(positions) == len(data["refs"])
                    and all(type(i) is int and 0 <= i < count for i in positions.values())
                    and list(positions.values()) == sorted(set(positions.values()))
                    and owners.keys() <= positions.keys() and set(owners.values()) <= positions.keys()):
                return cls(checkpoint, through, data["generation"], count, positions, owners, tuple(tail) if tail else None)
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        return None

    def current(self, session_id):
        return select(ContextSummary.id).where(
            ContextSummary.id == self.checkpoint_id, ContextSummary.session_id == session_id,
            ContextSummary.covered_through_message_id == self.through,
            ContextSummary.history_dependencies["generation"].astext == self.generation,
        ).exists()


async def checkpoint_structure(db, checkpoint):
    """Inspect only on installation, immediately before commit. Never wait for another writer."""
    await db.flush()
    summary = ContextSummary.__table__
    existing = await db.execute(select(Message.created_at, summary.c.history_dependencies).join(
        summary, summary.c.covered_through_message_id == Message.id,
    ).where(summary.c.id == checkpoint.id, summary.c.session_id == checkpoint.session_id,
            Message.id == checkpoint.covered_through_message_id, Message.session_id == checkpoint.session_id))
    row = existing.first()
    if not row or HistoryWindow.restore(checkpoint.id, checkpoint.covered_through_message_id, row[1]):
        return None
    if not await db.scalar(select(func.pg_try_advisory_xact_lock(
        func.hashtextextended(f"history:{checkpoint.session_id}", 0),
    ))):
        return None
    # The next statement gets a fresh snapshot after acquiring the lock shared by
    # message/attachment writers. Keep only the IDs and flags needed for selection.
    boundary = select(Message.created_at).where(Message.id == checkpoint.covered_through_message_id,
                                                Message.session_id == checkpoint.session_id).correlate(None).scalar_subquery()
    keys = ["skillLoad", "skillReferenceRead", "shellJobResults", "pendingAttachments", "voice"]
    todo = _HOST["toolName"].astext == "todo_write"
    dependency = (_HOST.has_any(array(keys)) | Message.attachments.any()
                  | _HOST["shellExecution"].has_key("currentDirectory")
                  | _HOST["toolName"].astext.in_(("load_skill", "read_skill_file"))
                  | func.jsonb_path_exists(_HOST, literal_column("'$.contextUpdates[*].systemProfile'"), type_=Boolean)
                  | _HOST["toolDiscovery"]["tools"].has_any(array(["notify", "silence"])))
    call = func.jsonb_array_elements(Message.tool_calls).table_valued("value", with_ordinality="position").render_derived()
    value = cast(call.c.value, JSONB)
    reduced = func.jsonb_build_object(literal_column("'id'"), value["id"], literal_column("'name'"), value["name"])
    calls = case((func.jsonb_typeof(Message.tool_calls) == "array",
                  select(func.jsonb_agg(aggregate_order_by(reduced, call.c.position), type_=JSONB)).select_from(call)
                  .correlate(Message).scalar_subquery()))
    query = select(Message.id, Message.role, Message.error_code, Message.tool_call_id, calls, _VISIBLE, dependency,
                   _HOST["runId"], _HOST["deferredMessageIds"], _HOST["chatUsageSample"], _HOST["computerRead"],
                   _HOST["repositoryInstructionTargets"], _HOST["fileActions"], _HOST["errorCode"],
                   todo, case(((Message.role == "user") | todo, Message.content))).where(
        Message.session_id == checkpoint.session_id, tuple_(*_ORDER) <= tuple_(boundary, checkpoint.covered_through_message_id),
    ).order_by(*_ORDER)
    rows = []
    async for row in await db.stream(query.execution_options(yield_per=512)):
        (key, role, error, call_id, calls, visible, needed, run, gaps, usage, read, targets, actions,
         failed, checklist, text) = row
        host = {"runId": run, "deferredMessageIds": gaps or (), "computerRead": read,
                "repositoryInstructionTargets": targets, "fileActions": actions or (), "errorCode": failed}
        if checklist:
            host["toolName"] = "todo_write"
        rows.append(SimpleNamespace(id=key, session_id=checkpoint.session_id, role=role, error_code=error,
                                    tool_call_id=call_id, tool_calls=calls, provider_data={"_matoloop": host},
                                    visible=visible, dependency=needed, usage=usage, content=text or ""))
    return PairedRecords((item for item in rows if item.visible), ToolPairs(rows))


async def store_window(db, checkpoint, count, refs, owners, tail):
    table = ContextSummary.__table__
    data = {"v": 1, "checkpoint": str(checkpoint.id), "through": str(checkpoint.covered_through_message_id), "generation": str(uuid4()),
            "count": count, "refs": refs, "owners": owners, "tail": tail}
    await db.execute(update(table).where(table.c.id == checkpoint.id, table.c.session_id == checkpoint.session_id,
                                         table.c.covered_through_message_id == checkpoint.covered_through_message_id)
                     .values(history_dependencies=data, updated_at=table.c.updated_at))


async def load_records(db, session_id, previous=None, *, compact=True):
    """Read membership first, then hydrate only new or changed payloads in that snapshot."""
    window = None
    query = select(Message.id, _VERSION, _VISIBLE, Message.attachments.any(), Message.created_at).where(Message.session_id == session_id)
    latest = (await db.execute(latest_checkpoint(session_id).with_only_columns(
        ContextSummary.id, ContextSummary.covered_through_message_id, ContextSummary.history_dependencies,
        Message.created_at,
    ).join(Message, Message.id == ContextSummary.covered_through_message_id).where(Message.session_id == session_id))).first()
    if latest:
        key, through, data, created = latest
        after = tuple_(*_ORDER) > tuple_(created, through)
        query = query.add_columns(after | (Message.role == "user"))
        window = HistoryWindow.restore(key, through, data) if compact else None
        if window:
            refs = Message.id == any_(cast(list(window.positions), ARRAY(Message.id.type)))
            parts = query.where(after).union_all(query.where(~after, refs)).subquery()
            query = select(parts).where(window.current(session_id)).order_by(parts.c.created_at, parts.c.id)
    else:
        query = query.add_columns(literal_column("true"))
    structure = (await db.execute(query if window else query.order_by(*_ORDER))).all()
    if window and (not structure or not window.positions.keys() <= {row[0] for row in structure}):
        return await load_records(db, session_id, compact=False)
    rows = {item.id: item for item in previous or () if item in db and "id" in vars(item)}
    batches = {True: {}, False: {}}
    for key, version, _, attached, _, body in structure:
        row = rows.get(key)
        if (row is None or attached or getattr(row, "_history_version", None) != version
                or not _REQUIRED.issubset(vars(row)) or row.attachments or (body and "content" not in vars(row))):
            batches[body][key] = version
    for body, missing in batches.items():
        if not missing:
            continue
        payloads = select(Message, _VERSION).options(selectinload(Message.attachments)).where(
            Message.session_id == session_id, Message.id == any_(cast(list(missing), ARRAY(Message.id.type))),
        ).execution_options(populate_existing=True, yield_per=256)
        if not body:
            payloads = payloads.options(defer(Message.content))
        async for message, version in await db.stream(payloads):
            if version == missing[message.id]:
                message._history_version = version
                rows[message.id] = message
                del missing[message.id]
        if missing:
            # A row moved between snapshots. Reconstruct once without joining
            # data from different versions or retrying an unstable window.
            return await _reconstruct(db, session_id)
    canonical = [rows[key] for key, *_ in structure if not window or key not in window.positions]
    pairs = ToolPairs(canonical)
    visible = [rows[key] for key, _, include, *_ in structure if include]
    if window:
        # Never pair an unbound legacy result across the cut. Only restore the
        # exact historical owners recorded by the validated checkpoint.
        pairs.owners = {**window.owners, **pairs.owners}
        for result, owner in window.owners.items():
            pairs.results.setdefault(owner, {})[rows[result].tool_call_id] = result
        pairs.window = window
    return PairedRecords(visible, pairs)


_REQUIRED = (frozenset(Message.__table__.columns.keys()) - {"content"}) | {"attachments"}


async def readback_sources(db, session_id, window, ids):
    """Resolve direct historical pages without trusting the tool label in a captured result."""
    from mato_loop_backend.agent.projection import _PROTECTED_RESULTS

    boundary = select(Message.created_at).where(Message.id == window.through).correlate(None).scalar_subquery()
    prefix = (Message.session_id == session_id) & (tuple_(*_ORDER) <= tuple_(boundary, window.through))
    sources = (await db.execute(select(Message.id, Message.created_at, _HOST["runId"].astext).where(
        prefix, Message.id.in_(ids), Message.role == "tool", _VISIBLE,
    ))).all()
    ranges = _HOST["runId"].astext.in_({run for _, _, run in sources if run})
    for key, created, run in sources:
        if run:
            continue
        # Include hidden results: they can interrupt a legacy batch.
        end = tuple_(created, key)
        start = select(*_ORDER).where(Message.session_id == session_id, Message.role != "tool",
                                      tuple_(*_ORDER) < end).order_by(*(c.desc() for c in _ORDER)).limit(1).correlate(None)
        ranges |= (tuple_(*_ORDER) >= start.scalar_subquery()) & (tuple_(*_ORDER) <= end)
    query = select(Message.id, Message.role, Message.error_code, Message.tool_call_id, Message.tool_calls,
                   _HOST["runId"], _VISIBLE).where(prefix, ranges).order_by(*_ORDER)
    rows = [SimpleNamespace(id=key, role=role, session_id=session_id, error_code=error, tool_call_id=call_id,
                            tool_calls=calls, provider_data={"_matoloop": {"runId": run}}, visible=visible,
                            content="", _deferred_body=True)
            for key, role, error, call_id, calls, run, visible in await db.execute(query)]
    visible = {row.id: row for row in rows if row.visible}
    evidence, owners, protected = {}, {}, []
    for result, owner in ToolPairs(rows).owners.items():
        if result not in ids or result not in visible or owner not in visible:
            continue
        message, batch = visible[result], visible[owner]
        call = next(call for call in batch.tool_calls if call.get("id") == message.tool_call_id)
        name = call.get("name")
        if name in {"session_read", "session_tool_result_read"}:
            return None  # Nested sources need the complete capture graph.
        if name in _PROTECTED_RESULTS:
            protected.append(result)
        owners[result] = owner
        evidence[owner], evidence[result] = batch, message
    if protected:
        for key, body in await db.execute(select(Message.id, Message.content).where(prefix, Message.id.in_(protected))):
            evidence[key].content = body
            evidence[key]._deferred_body = False
    if not await db.scalar(select(window.current(session_id))):
        return None
    return owners, list(evidence.values())


async def _reconstruct(db, session_id):
    result = await db.execute(select(Message, _VISIBLE).where(Message.session_id == session_id).order_by(*_ORDER)
                              .options(selectinload(Message.attachments)).execution_options(populate_existing=True))
    rows = result.all()
    return PairedRecords((item for item, include in rows if include), ToolPairs([item for item, _ in rows]))

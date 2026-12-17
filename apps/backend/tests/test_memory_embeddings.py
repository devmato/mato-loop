import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.memory.embeddings import (
    ACTIVE_EMBEDDING_PROFILE,
    DOCUMENT_PREFIX,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_SERVED_MODEL,
    QUERY_PREFIX,
    EmbeddingError,
    InfinityEmbeddingClient,
)
from mato_loop_backend.memory.episode_indexing import (
    EpisodeIndexService,
    _content_hash,
    _eligible_filters,
)
from mato_loop_backend.memory.indexing import MemoryIndexService
from mato_loop_backend.memory.service import MemoryService
from mato_loop_backend.models import (
    ChatSession,
    MemoryAudience,
    MemoryCategory,
    MemoryEmbedding,
    MemoryEmbeddingStatus,
    MemorySourceType,
    Message,
    MessageSearchChunk,
    UserAccount,
)


def _vector(value: float = 1.0) -> list[float]:
    return [value, *([0.0] * (EMBEDDING_DIMENSIONS - 1))]


async def test_ephemeral_messages_are_never_episode_indexed(request) -> None:
    if not request.config.getoption("--memory-db"):
        pytest.skip("requires migrated development PostgreSQL")
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from mato_loop_backend.config import get_runtime_config

    engine = create_async_engine(get_runtime_config().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            user = UserAccount(id=uuid4(), username=f"ephemeral-{uuid4().hex}", password_hash="test")
            session = ChatSession(id=uuid4(), user_id=user.id, session_type="ephemeral")
            message = Message(id=uuid4(), session_id=session.id, role="user", content="Private email")
            db.add_all([user, session, message])
            await db.flush()
            assert await EpisodeIndexService.enqueue(db, message) == 0
            assert await db.scalar(select(Message.id).where(Message.id == message.id, *_eligible_filters())) is None
            await db.rollback()
    finally:
        await engine.dispose()


async def test_infinity_client_applies_e5_prefixes_and_preserves_batch_order() -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING_SERVED_MODEL,
                "data": [
                    {"index": index, "embedding": _vector(index + 1.0)}
                    for index, _text in enumerate(payload["input"])
                ],
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = InfinityEmbeddingClient(http)

    query = await client.embed_query("Familie")
    documents = await client.embed_documents(["Erster Fakt", "Zweiter Fakt"])
    await client.close()

    assert requests[0]["input"] == [f"{QUERY_PREFIX}Familie"]
    assert requests[1]["input"] == [
        f"{DOCUMENT_PREFIX}Erster Fakt",
        f"{DOCUMENT_PREFIX}Zweiter Fakt",
    ]
    assert query[0] == 1.0
    assert [vector[0] for vector in documents] == [1.0, 2.0]


async def test_index_requests_yield_to_an_active_query_between_batches() -> None:
    first_batch_started = asyncio.Event()
    release_first_batch = asyncio.Event()
    query_started = asyncio.Event()
    release_query = asyncio.Event()
    trace = []

    async def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        trace.append(inputs)
        if inputs[0] == f"{DOCUMENT_PREFIX}1":
            first_batch_started.set()
            await release_first_batch.wait()
        elif inputs[0] == f"{QUERY_PREFIX}search":
            query_started.set()
            await release_query.wait()
            trace.append("query finished")
        return httpx.Response(200, json={"model": EMBEDDING_SERVED_MODEL, "data": [
            {"index": i, "embedding": _vector()} for i in range(len(inputs))
        ]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = InfinityEmbeddingClient(http)
        async with asyncio.TaskGroup() as group:
            group.create_task(client.embed_documents(["1", "2", "3"]))
            await first_batch_started.wait()
            group.create_task(client.embed_query("search"))
            await query_started.wait()
            release_first_batch.set()
            await asyncio.sleep(0)
            release_query.set()

    assert trace == [[f"{DOCUMENT_PREFIX}1", f"{DOCUMENT_PREFIX}2"], [f"{QUERY_PREFIX}search"],
                     "query finished", [f"{DOCUMENT_PREFIX}3"]]


async def test_infinity_client_rejects_invalid_dimensions() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": EMBEDDING_SERVED_MODEL,
                "data": [{"index": 0, "embedding": [1.0]}],
            },
        )

    client = InfinityEmbeddingClient(
        httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    with pytest.raises(EmbeddingError) as exc_info:
        await client.embed_query("Test")
    await client.close()

    assert exc_info.value.code == "memory.embeddingInvalidResponse"
    assert exc_info.value.transient is False


async def test_transient_index_failure_is_requeued_with_backoff() -> None:
    row = MemoryEmbedding(
        memory_id=uuid4(),
        profile_fingerprint="profile",
        content_hash="hash",
        status=MemoryEmbeddingStatus.RUNNING.value,
        attempts=1,
        claimed_at=datetime.now(UTC),
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = row

    await MemoryIndexService._record_failure(
        db,
        [(row.memory_id, "hash", "profile")],
        EmbeddingError("memory.embeddingUnavailable", transient=True),
    )

    assert row.status == MemoryEmbeddingStatus.QUEUED.value
    assert row.vector is None
    assert row.next_attempt_at is not None
    assert row.error_code == "memory.embeddingUnavailable"
    db.commit.assert_awaited_once()


async def test_memory_reconcile_only_requeues_matching_failed_rows() -> None:
    statuses = list(MemoryEmbeddingStatus)
    rows = [
        MemoryEmbedding(
            memory_id=uuid4(),
            profile_fingerprint=ACTIVE_EMBEDDING_PROFILE.fingerprint,
            content_hash=f"hash-{status.value}",
            status=status.value,
            attempts=3,
            error_code="memory.embeddingInvalidResponse",
        )
        for status in statuses
    ]
    result = Mock()
    result.all.return_value = [
        (row.memory_id, row.content_hash)
        for row in rows
    ]
    db = AsyncMock(spec=AsyncSession)
    db.execute.return_value = result
    db.get.side_effect = rows

    changed = await MemoryIndexService.reconcile(db, retry_failed=True)

    assert changed == 1
    assert [row.status for row in rows] == [
        MemoryEmbeddingStatus.QUEUED.value,
        MemoryEmbeddingStatus.RUNNING.value,
        MemoryEmbeddingStatus.READY.value,
        MemoryEmbeddingStatus.QUEUED.value,
    ]
    failed = rows[-1]
    assert failed.attempts == 0
    assert failed.error_code is None
    assert failed.next_attempt_at is None
    assert failed.claimed_at is None
    db.commit.assert_awaited_once()


async def test_episode_reconcile_only_requeues_matching_failed_chunks() -> None:
    statuses = list(MemoryEmbeddingStatus)
    messages = [
        Message(
            id=uuid4(),
            session_id=uuid4(),
            role="user",
            content=f"Episode in state {status.value}",
        )
        for status in statuses
    ]
    chunks = [
        MessageSearchChunk(
            message_id=message.id,
            chunk_index=0,
            content=message.content,
            content_hash=_content_hash(message.content),
            profile_fingerprint=ACTIVE_EMBEDDING_PROFILE.fingerprint,
            status=status.value,
            attempts=3,
            error_code="memory.embeddingInvalidResponse",
        )
        for message, status in zip(messages, statuses, strict=True)
    ]
    removed = Mock(rowcount=0)
    message_result = Mock()
    message_result.all.return_value = messages
    chunk_result = Mock()
    chunk_result.all.return_value = chunks
    db = AsyncMock(spec=AsyncSession)
    db.execute.side_effect = [removed, Mock(all=lambda: [])]
    db.scalars.side_effect = [message_result, chunk_result]

    changed = await EpisodeIndexService.reconcile(db, retry_failed=True)

    assert changed == 1
    assert [chunk.status for chunk in chunks] == [
        MemoryEmbeddingStatus.QUEUED.value,
        MemoryEmbeddingStatus.RUNNING.value,
        MemoryEmbeddingStatus.READY.value,
        MemoryEmbeddingStatus.QUEUED.value,
    ]
    failed = chunks[-1]
    assert failed.attempts == 0
    assert failed.error_code is None
    assert failed.next_attempt_at is None
    assert failed.claimed_at is None
    db.commit.assert_awaited_once()


async def test_memory_creation_enqueues_embedding_in_same_service_transaction(
    monkeypatch,
) -> None:
    db = AsyncMock(spec=AsyncSession)
    enqueue = AsyncMock()
    monkeypatch.setattr(MemoryIndexService, "enqueue", enqueue)

    memory = await MemoryService._create(
        db,
        owner_id=uuid4(),
        content="Ein neuer Fakt",
        category=MemoryCategory.FACT,
        source_type=MemorySourceType.MANUAL,
        audience=MemoryAudience.PRIVATE_ONLY,
    )

    enqueue.assert_awaited_once_with(db, memory)
    assert memory.pinned is False
    assert memory.seen_at is not None
    db.commit.assert_not_awaited()


@pytest.mark.parametrize(
    "source_type", [MemorySourceType.TOOL_CALL, MemorySourceType.DREAMING]
)
async def test_automatic_memory_creation_starts_unseen(
    monkeypatch, source_type: MemorySourceType
) -> None:
    db = AsyncMock(spec=AsyncSession)
    monkeypatch.setattr(MemoryIndexService, "enqueue", AsyncMock())

    memory = await MemoryService._create(
        db,
        owner_id=uuid4(),
        content="Automatisch erkannter Fakt",
        category=MemoryCategory.FACT,
        source_type=source_type,
        audience=MemoryAudience.PRIVATE_ONLY,
    )

    assert memory.seen_at is None

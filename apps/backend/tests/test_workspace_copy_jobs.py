import asyncio
import base64
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api import copy_jobs
from mato_loop_backend.api.routes import workspace
from mato_loop_backend.execution import (
    MAX_TRANSFER_BYTES,
    EventMessage,
    ResponseMessage,
    execution_agent_connections,
)
from mato_loop_backend.execution.protocol import EXPLORER_COPY_OPERATIONS


@pytest.fixture
async def explorer(monkeypatch):
    owner = SimpleNamespace(id=uuid4(), is_active=True)
    source, target = uuid4(), uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = SimpleNamespace(id=source, user_id=owner.id, integrated=False, revoked_at=None)
    monkeypatch.setattr(copy_jobs.SettingsStore, "load", AsyncMock(side_effect=lambda db, model: model()))
    db.get.return_value = owner
    db.scalars.return_value = Mock(all=lambda: [])
    db.__aenter__.return_value = db
    monkeypatch.setattr(copy_jobs, "AsyncSessionFactory", lambda: db)
    operations = EXPLORER_COPY_OPERATIONS | {"filesystem.stat", "filesystem.copy", "filesystem.import", "filesystem.export"}
    monkeypatch.setattr(execution_agent_connections, "generation", lambda _: 7)
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: operations)
    monkeypatch.setattr(execution_agent_connections, "transfer_url", lambda _, ticket: f"/workspace/transfers/{ticket}")
    app = FastAPI()
    app.include_router(workspace.router)
    app.dependency_overrides[workspace.require_user] = lambda: owner
    app.dependency_overrides[workspace.get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        try:
            yield client, owner, source, target, db
        finally:
            await copy_jobs.shutdown()


def _response(**result):
    return ResponseMessage(type="response", id=uuid4(), ok=True, result=result)


def _missing():
    return ResponseMessage(type="response", id=uuid4(), ok=False, error={"code": "path.notFound"})


async def _start(client, source, target, *paths):
    response = await client.post("/workspace/copy-jobs", json={
        "source_agent_id": str(source), "destination_agent_id": str(target), "folder": "/to", "paths": paths,
    })
    assert response.status_code == 202
    job = response.json()
    assert job["sourceAgentId"] == str(source) and job["destinationAgentId"] == str(target)
    return UUID(job["id"])


async def _result(client):
    async with asyncio.timeout(3):
        while True:
            job = (await client.get("/workspace/copy-jobs")).json()["jobs"][0]
            if job["status"] not in {"running", "cancelling"}:
                return job
            await asyncio.sleep(0.005)


@pytest.mark.parametrize("local", [True, False])
async def test_older_agent_needs_update_before_starting_any_copy(explorer, monkeypatch, local):
    client, _, source, target, _ = explorer
    legacy = frozenset({"filesystem.stat", "filesystem.copy", "filesystem.export", "filesystem.import"})
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: legacy)
    response = await client.post("/workspace/copy-jobs", json={
        "source_agent_id": str(source), "destination_agent_id": str(source if local else target),
        "folder": "/to", "paths": ["/from/small.txt"],
    })
    assert response.status_code == 409 and response.json()["detail"] == "executionAgent.updateRequired"


async def test_local_job_tracks_large_files_and_never_retries_uncertain_writes(explorer, monkeypatch):
    client, _, agent, _, db = explorer
    size = MAX_TRANSFER_BYTES + 1
    writes = []

    async def request(agent_id, operation, args, **options):
        assert agent_id == agent and options["expected_generation"] == 7
        if operation == "filesystem.stat":
            if args["path"] in {"/to/x.bin", "/from/y.bin"}:
                return _response(path=args["path"], kind="file", size=size, modifiedAt=1.0)
            return _missing()
        assert operation == "filesystem.copy.local"
        writes.append(args["destination"])
        if len(writes) == 1:
            return _response(path=args["destination"])
        return ResponseMessage(type="response", id=uuid4(), ok=False, error={"code": "file.changed"})

    monkeypatch.setattr(execution_agent_connections, "request", request)
    await _start(client, agent, agent, "/to/x.bin", "/from/y.bin")
    job = await _result(client)
    assert job["completed"] == ["/to/x - Kopie.bin"] and job["bytes"] == size
    assert job["status"] == "failed" and job["error"] == "file.changed"
    assert writes == ["/to/x - Kopie.bin", "/to/y.bin"] and db.commit.await_count == 2


async def test_batch_uses_directory_snapshots_and_retries_only_exclusive_name_conflicts(explorer, monkeypatch):
    client, _, agent, _, _ = explorer
    operations = execution_agent_connections.snapshot(agent) | {"filesystem.list"}
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda _: operations)
    names = [f"item-{index}.txt" for index in range(100)]
    queries = []

    async def request(agent_id, operation, args, **options):
        if operation != "filesystem.copy.local":
            queries.append((operation, args["path"]))
            children = names if args["path"] == "/from" else names[:1]
            return _response(entries=[dict(name=n, path=f'{args["path"]}/{n}', size=1, kind="file", modifiedAt=1.0)
                                      for n in children], hasMore=False, nextOffset=None)
        if args["destination"] == "/to/item-0 - Kopie.txt":
            return ResponseMessage(type="response", id=uuid4(), ok=False, error={"code": "path.exists"})
        return _response(path=args["destination"])

    monkeypatch.setattr(execution_agent_connections, "request", request)
    await _start(client, agent, agent, *(f"/from/{name}" for name in names))
    job = await _result(client)
    assert queries == [("filesystem.list", "/from"), ("filesystem.list", "/to")]
    assert job["status"] == "completed" and job["completed"][0] == "/to/item-0 - Kopie (2).txt"
    assert job["bytes"] == 100


@pytest.mark.parametrize("published", [False, True])
async def test_owner_only_progress_and_cancellation_stop_the_batch(explorer, monkeypatch, published):
    client, owner, agent, _, _ = explorer
    started = asyncio.Event()
    stopped = asyncio.Event()
    acknowledge = asyncio.Event()

    async def request(agent_id, operation, args, **options):
        if operation == "filesystem.stat":
            if args["path"].startswith("/to/"):
                return _missing()
            return _response(path=args["path"], kind="file", size=15, modifiedAt=1.0)
        options["on_event"](EventMessage(type="event", id=uuid4(), event="progress", data='{"bytes":9,"total":15}'))
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            await acknowledge.wait()
            if published:
                return _response(path=args["destination"])
            raise

    monkeypatch.setattr(execution_agent_connections, "request", request)
    job_id = await _start(client, agent, agent, "/a", "/b")
    await asyncio.wait_for(started.wait(), 2)
    url = f"/workspace/copy-jobs/{job_id}"
    original_id = owner.id
    owner.id = uuid4()
    assert (await client.get("/workspace/copy-jobs")).json() == {"jobs": []}
    assert (await client.delete(url)).status_code == 404
    owner.id = original_id
    job = (await client.get("/workspace/copy-jobs")).json()["jobs"][0]
    assert (job["bytes"], job["total"]) == (9, 30)
    assert (await client.delete(url)).status_code == 200
    await asyncio.wait_for(stopped.wait(), 1)
    assert (await client.get("/workspace/copy-jobs")).json()["jobs"][0]["status"] == "cancelling"
    acknowledge.set()
    job = await _result(client)
    assert job["status"] == "cancelled" and job["completed"] == (["/to/a"] if published else [])


@pytest.mark.parametrize("data, late_cancel", [(b"", False), (b"sample" * 900_000, False), (b"published", True)],
                         ids=["empty", "larger-than-buffer", "cancel-after-publish"])
async def test_computer_copy_relays_through_http_routes(explorer, monkeypatch, data, late_cancel):
    client, _, source, target, _ = explorer
    digest = hashlib.sha256(data)
    received = []
    published = asyncio.Event()
    monkeypatch.setattr(workspace, "_transfer_agent", AsyncMock(side_effect=[source, target]))

    async def request(agent_id, operation, args, **options):
        if operation == "filesystem.stat":
            if agent_id == target:
                return _missing()
            return _response(path=args["path"], kind="file", size=len(data), modifiedAt=1.0)
        spec = args["transfer"]
        headers = {"X-Mato-Transfer-Token": spec["token"]}
        if operation == "filesystem.export.stream":
            headers["Digest"] = "sha-256=" + base64.b64encode(digest.digest()).decode()
            response = await client.put(spec["url"], content=data, headers=headers)
            assert response.status_code == 204
            return _response(size=len(data), sha256=digest.hexdigest())
        assert operation == "filesystem.import.stream" and args["overwrite"] is False
        response = await client.get(spec["url"], headers=headers)
        received.append(response.content)
        if late_cancel:
            published.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.Event().wait()
        return _response(path=args["path"], size=args["size"], sha256=args["sha256"])

    monkeypatch.setattr(execution_agent_connections, "request", request)
    job_id = await _start(client, source, target, "C:/path/a.dat")
    if late_cancel:
        await asyncio.wait_for(published.wait(), 2)
        await client.delete(f"/workspace/copy-jobs/{job_id}")
    job = await _result(client)
    assert job["status"] == "completed" and job["completed"] == ["/to/a.dat"]
    assert received == [data]

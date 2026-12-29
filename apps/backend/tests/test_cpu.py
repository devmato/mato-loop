import asyncio
import json
from uuid import uuid4

from mato_loop_backend.agent import cpu
from mato_loop_backend.agent.context import ContextManager


def test_capacity_keeps_host_and_container_headroom(tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable: 524288 kB")
    monkeypatch.setattr(cpu.os, "sched_getaffinity", lambda _: range(8))
    (tmp_path / "cgroup.controllers").touch()
    (tmp_path / "cpu.max").write_text("300000 100000")
    (tmp_path / "memory.max").write_text(str(512 << 20))
    (tmp_path / "memory.current").write_text("0")
    assert cpu._capacity(tmp_path, meminfo) == 2
    (tmp_path / "memory.current").write_text(str(224 << 20))
    assert cpu._capacity(tmp_path, meminfo) == 0


async def test_large_browser_deltas_match_local_projection_and_share_one_worker(monkeypatch):
    monkeypatch.setattr(cpu, "_capacity", lambda: 1)
    tab = str(uuid4())
    original = "\n".join(f"- Field {i % 1200}" for i in range(2200))
    messages = []
    for action, text in [("inspect", original), ("fill", original.replace("Field 8\n", "Ä\n"))]:
        messages.extend([
            {"role": "assistant", "tool_calls": [
                {"id": action, "name": "browser", "arguments": {"action": action}},
            ]},
            {"role": "tool", "tool_call_id": action, "content": json.dumps({
                "tabId": tab, "url": "https://example.test/", "text": text,
                "data": {"snapshotSha256": "a" * 64},
            })},
        ])
    expected = ContextManager.provider_inputs(messages, modalities=frozenset(), evicted=set())
    async with cpu.cpu_pool() as pool:
        assert not pool.workers
        for owner in (uuid4(), uuid4()):
            actual = await ContextManager.prepare_provider_inputs(
                messages, cpu_owner=owner, modalities=frozenset(), evicted=set(),
            )
            assert actual == expected
            assert len(pool.workers) == 1
    assert not pool.workers


async def test_queue_rotates_owners_and_releases_waiters_under_pressure():
    a, b = uuid4(), uuid4()
    completed = []
    async with cpu.cpu_pool() as pool:
        async def submit(owner):
            await pool.submit(owner, b"[[],[]]\n", 1)
            completed.append(owner)

        await asyncio.gather(submit(a), submit(a), submit(a), submit(b))
        assert completed == [a, b, a, a]
        first = asyncio.create_task(pool.submit(a, b"[[],[]]\n", 1))
        await asyncio.sleep(0)
        await pool.submit(b, b"[[],[]]\n", 0)
        assert await first is None


async def test_worker_failure_uses_the_same_local_diff(monkeypatch):
    monkeypatch.setattr(cpu, "_capacity", lambda: 1)
    monkeypatch.setattr(cpu.snapshot_worker, "__file__", "/nonexistent/snapshot_worker.py")
    async with cpu.cpu_pool():
        actual = await cpu.snapshot_diff(uuid4(), ["original\n"], ["changed\n"])
        assert actual == "--- previous\n+++ current\n@@ -1 +1 @@\n-original\n+changed\n"

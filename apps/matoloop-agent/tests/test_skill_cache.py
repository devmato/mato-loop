import asyncio
import hashlib
import io
import json
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from matoloop_agent.cache import SessionCache
from matoloop_agent.config import AgentConfig
from matoloop_agent.errors import AgentError
from matoloop_agent.platform import current_platform
from matoloop_agent.protocol import SkillCachePrepareArguments
from matoloop_agent.skill_cache import SkillCache, claim_session_cache
from matoloop_agent.transfer import TransferClient


def revision(files):
    digest = hashlib.sha256()
    for path, (content, executable) in sorted(files.items()):
        digest.update(json.dumps([path, executable, len(content)]).encode() + b"\0")
        digest.update(content)
    return digest.hexdigest()


@unittest.skipIf(sys.platform == "win32", "POSIX cache clearing uses a directory descriptor")
class PosixSkillCacheLockTests(unittest.TestCase):
    def test_publication_waits_for_an_in_progress_cache_clear(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "source.zip"
            with zipfile.ZipFile(archive, "w") as source:
                source.writestr("demo/SKILL.md", b"instructions")
            cache = SessionCache(root, 4096)
            skills = SkillCache(cache)
            clearing, resume, published = threading.Event(), threading.Event(), threading.Event()
            clear_fd, evict = cache._clear_fd, cache.evict

            def pause_clear(fd):
                clearing.set()
                if not resume.wait(5):
                    raise TimeoutError("Test did not release cache clearing")
                return clear_fd(fd)

            def after_publication():
                published.set()
                return evict()

            with (
                patch.object(cache, "_clear_fd", pause_clear),
                patch.object(cache, "evict", after_publication),
                ThreadPoolExecutor(max_workers=2) as workers,
            ):
                clear = workers.submit(cache.clear)
                try:
                    self.assertTrue(clearing.wait(5))
                    publish = workers.submit(
                        skills._publish,
                        archive,
                        "a" * 64,
                        "demo",
                        revision({"SKILL.md": (b"instructions", False)}),
                        ("backend", "session", "run"),
                    )
                    # The unfixed publisher reaches eviction before the blocked clear resumes.
                    published.wait(1)
                finally:
                    resume.set()
                clear.result(timeout=5)
                path = publish.result(timeout=5)
            self.assertEqual((path / "SKILL.md").read_bytes(), b"instructions")


def build_runtime(root):
    config = AgentConfig(homeDirectory=root, maxSessionCacheBytes=4096)
    config._data_directory = root
    return current_platform().build_runtime(config, "test", transfer_client=object())


class SkillCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_package_runs_with_relative_assets_and_survives_eviction_until_release(self):
        files = {
            "SKILL.md": (
                b"---\nname: demo\ndescription: Demonstrate resources.\n---\nRun scripts/run.py."
            ),
            "scripts/run.py": (
                b"from pathlib import Path\nimport sys\n"
                b"source = Path(__file__).parent.parent / 'assets/input.bin'\n"
                b"Path(sys.argv[1]).write_bytes(source.read_bytes())\n"
            ),
            "assets/input.bin": b"\x00\xffresource",
        }

        def encode(entries):
            source = io.BytesIO()
            with zipfile.ZipFile(source, "w") as archive:
                for path, content in entries.items():
                    info = zipfile.ZipInfo("demo/" + path)
                    info.external_attr = (stat.S_IFREG | 0o755) << 16
                    archive.writestr(info, content)
            tree_revision = revision({path: (data, True) for path, data in entries.items()})
            return source.getvalue(), tree_revision

        content, first_revision = encode(files)
        newer_content, newer_revision = encode({**files, "assets/input.bin": b"new resource"})
        arguments = SkillCachePrepareArguments(
            runId=str(uuid4()),
            sessionId=str(uuid4()),
            name="demo",
            revision=first_revision,
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            transfer={
                "url": f"http://backend/api/workspace/transfers/{uuid4()}",
                "token": "ticket",
            },
        )
        version = arguments.model_copy(
            update={
                "revision": newer_revision,
                "size": len(newer_content),
                "sha256": hashlib.sha256(newer_content).hexdigest(),
                "transfer": arguments.transfer.model_copy(
                    update={"url": f"http://backend/api/workspace/transfers/{uuid4()}"}
                ),
            }
        )
        other = arguments.model_copy(update={"session_id": str(uuid4()), "run_id": str(uuid4())})
        downloads = []

        def download(request):
            downloads.append(request.url)
            data = newer_content if str(request.url) == version.transfer.url else content
            return httpx.Response(200, content=data)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = build_runtime(root)
            cache = runtime.cache
            skills = SkillCache(cache)
            async with httpx.AsyncClient(transport=httpx.MockTransport(download)) as http:
                transfer = TransferClient(
                    max_bytes=4096,
                    backend_url="ws://backend/api/execution-agents/connect",
                    access_key="key",
                    client=http,
                )
                first, second = await asyncio.gather(
                    skills.prepare(arguments, "backend", transfer),
                    skills.prepare(other, "backend", transfer),
                )
                self.assertEqual(first, second)
                self.assertEqual(len(downloads), 1)
                path = Path(first["path"])
                new_path = Path((await skills.prepare(version, "backend", transfer))["path"])
                isolated_result = await skills.prepare(arguments, "other-backend", transfer)
                isolated = Path(isolated_result["path"])
                self.assertEqual(len({path, new_path, isolated}), 3)
                with self.assertRaises(AgentError) as denied:
                    runtime.filesystem.upsert((path / "SKILL.md").as_posix(), "modified")
                self.assertEqual(denied.exception.code, "path.accessDenied")
                with self.assertRaises(AgentError):
                    runtime.filesystem.rename(cache.root.as_posix(), (root / "moved").as_posix())
                skills.disconnect()
                runtime = build_runtime(root)
                cache = runtime.cache
                skills = SkillCache(cache)
                self.assertEqual(await skills.prepare(other, "backend", transfer), first)
                self.assertEqual(len(downloads), 3)
                skills.disconnect()
                asset = path / "assets/input.bin"
                original_mode = stat.S_IMODE(asset.stat().st_mode)
                asset.chmod(0o700)
                asset.write_bytes(b"corrupted!")  # Same length and executable flag as before.
                asset.chmod(original_mode)
                skills = SkillCache(build_runtime(root).cache)
                await skills.prepare(arguments, "backend", transfer)
                self.assertEqual(asset.read_bytes(), files["assets/input.bin"])
                cache = skills.cache
                await skills.prepare(other, "backend", transfer)
                cache.max_bytes = 0
                # A blocked transfer for another run must not delay this lease release.
                started = asyncio.Event()

                async def blocked_download(*args, **kwargs):
                    started.set()
                    await asyncio.Future()

                with patch.object(transfer, "download", blocked_download):
                    pending = asyncio.create_task(skills.prepare(other, "third-backend", transfer))
                    try:
                        await asyncio.wait_for(started.wait(), 5)
                        await asyncio.wait_for(
                            skills.release("backend", arguments.session_id, arguments.run_id), 5
                        )
                    finally:
                        pending.cancel()
                        await asyncio.gather(pending, return_exceptions=True)
                self.assertFalse(new_path.parent.exists())
                self.assertFalse(isolated.parent.exists())
                subprocess.run(
                    [sys.executable, str(path / "scripts/run.py"), str(root / "output.bin")],
                    check=True,
                    cwd=root,
                )
                self.assertEqual((root / "output.bin").read_bytes(), b"\x00\xffresource")
                with self.assertRaises(AgentError):
                    cache.clear()
                await skills.release("backend", other.session_id, other.run_id)
                self.assertFalse(path.parent.exists())

    def test_running_agent_excludes_another_cache_user(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with claim_session_cache(root), self.assertRaises(AgentError) as busy:
                with claim_session_cache(root):
                    self.fail("A second cache user acquired the running Agent's lock")
            self.assertEqual(busy.exception.code, "cache.busy")

    async def test_prepare_rejects_archive_escape_and_links(self):
        for member, mode in (("demo/../../outside", stat.S_IFREG), ("demo/link", stat.S_IFLNK)):
            with self.subTest(member=member), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                archive = root / "source.zip"
                with zipfile.ZipFile(archive, "w") as source:
                    info = zipfile.ZipInfo(member)
                    info.external_attr = mode << 16
                    source.writestr(info, b"outside")
                skills = SkillCache(build_runtime(root).cache)
                with self.assertRaises(AgentError):
                    skills._publish(
                        archive, "a" * 64, "demo", "a" * 64, ("backend", "session", "run")
                    )
                self.assertFalse((root / "outside").exists())

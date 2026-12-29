import asyncio
import errno
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from matoloop_agent.activity import AgentActivity
from matoloop_agent.integrated_idle import _other_user_processes, _watch_idle


class AgentActivityTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_work_and_new_work_during_grace_share_one_assertion(self):
        release = Mock()
        acquire = Mock(return_value=release)
        inhibitor = AgentActivity(acquire)
        loop = asyncio.get_running_loop()
        with patch.object(loop, "call_later") as schedule:
            with inhibitor.hold():
                with inhibitor.hold():
                    acquire.assert_called_once_with()
                self.assertTrue(inhibitor.is_busy)
                schedule.assert_not_called()
            self.assertFalse(inhibitor.is_busy)
            schedule.assert_called_once_with(300, inhibitor.close)

            with inhibitor.hold():
                schedule.return_value.cancel.assert_called_once_with()
                release.assert_not_called()
            self.assertEqual(schedule.call_count, 2)
            acquire.assert_called_once_with()

            schedule.call_args.args[1]()
            release.assert_called_once_with()
            inhibitor.close()
            release.assert_called_once_with()

    async def test_denied_assertion_does_not_interrupt_work_and_can_be_retried(self):
        release = Mock()
        acquire = Mock(side_effect=[PermissionError("denied"), release])
        inhibitor = AgentActivity(acquire)
        with self.assertLogs("matoloop_agent.activity", level="WARNING"), inhibitor.hold():
            release.assert_not_called()
        with inhibitor.hold():
            self.assertEqual(acquire.call_count, 2)
        inhibitor.close()
        release.assert_called_once_with()


@unittest.skipUnless(sys.platform.startswith("linux"), "Supervised Linux worker")
class IntegratedIdleTests(unittest.IsolatedAsyncioTestCase):
    async def test_release_of_backend_hold_restarts_idle_but_timeout_edits_do_not(self):
        agent = SimpleNamespace(activity=AgentActivity(lambda: None), is_busy=False)
        reader, worker = asyncio.StreamReader(), Mock()
        with (
            patch("matoloop_agent.integrated_idle.monotonic", return_value=10) as clock,
            patch("matoloop_agent.integrated_idle._other_user_processes", return_value=False) as ps,
        ):
            reader.feed_data(b"30\n0\n")
            watch = asyncio.create_task(_watch_idle(agent, worker, reader))
            await asyncio.sleep(0)
            clock.return_value = 100
            reader.feed_data(b"30\n")
            await asyncio.sleep(0)
            self.assertEqual(agent.activity.last_active, 100)
            ps.assert_not_called()
            clock.return_value = 120
            reader.feed_data(b"10\n")
            await asyncio.wait_for(watch, 1)
            worker.cancel.assert_called_once_with()

    def test_only_live_other_processes_of_this_uid_block_idle_expiry(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = Path(temporary)
            pid, uid = os.getpid(), os.getuid()
            for offset, owner, state in ((0, uid, "S"), (1, uid + 1, "R"), (2, uid, "Z")):
                path = proc / str(pid + offset)
                path.mkdir()
                (path / "status").write_text(f"State:\t{state}\nUid:\t{owner}\n")
            self.assertFalse(_other_user_processes(proc))
            (path / "status").write_text(f"State:\tS\nUid:\t{uid}\n")
            self.assertTrue(_other_user_processes(proc))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux logind adapter")
class LinuxSleepInhibitorTests(unittest.TestCase):
    def test_permission_denial_falls_back_to_idle_only(self):
        from matoloop_agent.platform_linux import LinuxPlatform

        lib = Mock()
        lib.sd_bus_open_system.return_value = 0
        lib.sd_bus_set_method_call_timeout.return_value = 0
        lib.sd_bus_call_method.side_effect = [-errno.EACCES, 0]
        lib.sd_bus_message_read.return_value = 1
        with (
            patch.dict(os.environ, {"MATOLOOP_AGENT_CONTAINER": "0"}),
            patch("matoloop_agent.platform_linux.ctypes.CDLL", return_value=lib),
            patch("matoloop_agent.platform_linux.os.dup"),
        ):
            LinuxPlatform().inhibit_idle_sleep()
        self.assertEqual(
            [request.args[8] for request in lib.sd_bus_call_method.call_args_list],
            [b"idle:sleep", b"idle"],
        )

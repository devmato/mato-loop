import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

if sys.platform == "linux":
    import fcntl

    from matoloop_agent import integrated, supervisor
    from matoloop_agent.config import ConnectionConfig
    from matoloop_agent.platform_linux import LinuxPlatform
    from matoloop_agent.temporary import temporary_directory

BACKEND = "ws://backend/api/execution-agents/connect"
USER = "2623bdc1-185e-4e52-a165-3c548b39c124"
AGENT = "15d1a42b-b645-4918-8591-80727b38953b"
ENTRY = {"userId": USER, "agentId": AGENT}
RESET = {**ENTRY, "resetRevision": 2, "pairingToken": "pending", "wake": True, "username": "Viktor"}


@unittest.skipUnless(sys.platform == "linux", "Linux container only")
class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_idle_policy_requires_bounded_integer_and_boolean(self):
        invalid = {"idleSeconds": (True, -1, 604801, 1.5, "30", None), "wake": (1, "false", None)}
        for field, values in invalid.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    supervisor.Assignment(**ENTRY, **{field: value})

    def test_reset_requires_explicit_positive_revision_and_live_pairing_request(self):
        invalid = [{"resetRevision": v} for v in (None, False, True, 0, -1, 1.0, "1")]
        invalid.extend([{"pairingToken": None}, {"wake": False}, {"home": "/home/other"}])
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                supervisor.Assignment(**{**RESET, **fields})

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() == 0, "Root-owned files")
    def test_only_private_unambiguous_assignments_can_start_agents(self):
        self.enterContext(patch.object(supervisor, "PROVISIONING", self.root))
        path = self.root / "agents.json"
        path.touch(mode=0o600)
        for entries in (
            [{**ENTRY, "home": "/tmp"}],
            [{**ENTRY, "command": "id"}],
            [{**ENTRY, "userId": USER.upper()}],
            [ENTRY, {**ENTRY, "agentId": str(uuid4())}],
            [ENTRY, {**ENTRY, "userId": str(uuid4())}],
        ):
            path.write_text(json.dumps(entries))
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                supervisor.read_assignments()
        path.write_text(json.dumps([ENTRY]))
        self.assertEqual(supervisor.read_assignments()[USER].agent_id, AGENT)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            supervisor.read_assignments()
        (self.root / "heartbeat").symlink_to(path)
        with self.assertRaises(OSError):
            supervisor._heartbeat()

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() == 0, "Root-owned ledger")
    def test_recreation_never_recycles_uids_or_adopts_a_replaced_home(self):
        self.enterContext(patch.object(supervisor, "HOME", self.root))
        self.enterContext(patch.object(supervisor, "_account_command"))
        self.enterContext(patch.object(supervisor.pwd, "getpwall", return_value=[]))
        reserved = SimpleNamespace(gr_gid=10001, gr_name="browser", gr_mem=[])
        self.enterContext(patch.object(supervisor.grp, "getgrall", return_value=[reserved]))
        fd = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        first = supervisor.Accounts(fd)
        account = first.prepare(USER, "Viktor")
        self.assertEqual(account, supervisor.Account(uid=10002, name="viktor"))
        self.assertEqual(stat.S_IMODE(first.path.stat().st_mode), 0o600)
        restored = supervisor.Accounts(fd)
        other = restored.prepare(str(uuid4()), "Víktor")
        self.assertEqual(other, supervisor.Account(uid=10003, name="mato10003"))
        self.assertEqual(restored.prepare(USER, "Renamed"), account)
        home = self.root / "viktor"
        home.rmdir()
        home.symlink_to(self.root)
        with self.assertRaises(ValueError):
            restored.prepare(USER, "Viktor")
        self.assertEqual(self.root.stat().st_uid, 0)

    @unittest.skipUnless(sys.platform == "linux" and os.getuid() == 0, "Root-owned ledger")
    def test_numeric_ledger_keeps_old_homes_and_detects_orphaned_named_homes(self):
        self.enterContext(patch.object(supervisor, "HOME", self.root))
        self.enterContext(patch.object(supervisor, "_account_command"))
        fd = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        ledger = self.root / ".matoloop-uids.json"
        ledger.touch(mode=0o600)
        ledger.write_text(json.dumps({USER: 10002}))
        accounts = supervisor.Accounts(fd)
        legacy = accounts.prepare(USER, "Viktor")
        self.assertEqual(legacy, supervisor.Account(uid=10002, name="mato10002"))
        self.assertTrue((self.root / "mato10002").is_dir())
        self.assertEqual(accounts.prepare(str(uuid4()), "root").name, "mato10003")
        self.assertEqual(supervisor.Accounts(fd).by_user[USER], legacy)
        (self.root / "anna").mkdir()
        with self.assertRaises(ValueError):
            supervisor.Accounts(fd)

    def test_login_names_cannot_supply_paths_options_or_claim_future_fallbacks(self):
        for username, expected in (
            ("Grüße Welt", "grusse-welt"),
            ("-a/../b", "a-b"),
            ("x" * 120, "x" * 32),
            ("...", "mato10002"),
            ("mato10003", "mato10002"),
            ("browser", "mato10002"),
        ):
            with self.subTest(username=username):
                self.assertEqual(supervisor._login_name(username, 10002, {"browser"}), expected)

    def test_launch_drops_privileges_and_never_inherits_control_secrets(self):
        assignment = supervisor.Assignment(**ENTRY, pairingToken="pending")
        with (
            patch.dict(os.environ, {"CONTROL": "private", "PYTHONPATH": "/untrusted"}),
            patch.object(subprocess, "Popen") as launch,
        ):
            supervisor.launch(supervisor.Account(uid=10003, name="viktor"), assignment, BACKEND)
        args, kwargs = launch.call_args
        self.assertEqual(args[0], [sys.executable, "-I", "-m", "matoloop_agent.integrated"])
        self.assertEqual((kwargs["user"], kwargs["group"]), (10003, 10003))
        self.assertEqual(kwargs["extra_groups"], [])
        self.assertEqual(kwargs["umask"], 0o077)
        self.assertEqual(kwargs["stdin"], subprocess.PIPE)
        self.assertEqual(kwargs["bufsize"], 0)
        env = kwargs["env"]
        self.assertFalse({"CONTROL", "PYTHONPATH", "MATOLOOP_AGENT_INSTALL_ROOT"} & env.keys())
        self.assertEqual(env["MATOLOOP_AGENT_PAIRING_TOKEN"], "pending")
        self.assertEqual((env["USER"], env["LOGNAME"]), ("viktor", "viktor"))
        self.assertEqual(env["HOME"], "/home/viktor")
        self.assertEqual(env["TMPDIR"], "/home/viktor/tmp")

    def _worker(self):
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        reader = self.enterContext(os.fdopen(read_fd, "rb", buffering=0))
        writer = self.enterContext(os.fdopen(write_fd, "wb", buffering=0))
        return Mock(stdin=writer, poll=Mock(return_value=None)), reader

    def _service(self):
        self.enterContext(patch.object(supervisor, "_identity", return_value=(True, True, True)))
        account = supervisor.Account(uid=10002, name="viktor")
        accounts = SimpleNamespace(by_user={USER: account}, prepare=Mock(return_value=account))
        worker, reader = self._worker()
        launch = self.enterContext(patch.object(supervisor, "launch", return_value=worker))
        return supervisor.Supervisor(accounts, BACKEND), launch, reader

    def test_only_demand_starts_workers_and_idle_changes_do_not_restart_them(self):
        service, launch, reader = self._service()
        worker = launch.return_value
        sleeping = {USER: supervisor.Assignment(**ENTRY)}
        always = {USER: supervisor.Assignment(**ENTRY, idleSeconds=0)}
        with patch.object(supervisor, "_kill_remaining", return_value=set()):
            service.reconcile(sleeping)
            service.accounts.prepare.assert_not_called()
            service.reconcile({USER: supervisor.Assignment(**ENTRY, username="Viktor", wake=True)})
            service.accounts.prepare.assert_called_once_with(USER, "Viktor")
            self.assertEqual(reader.read(64), b"1800\n")
            self.assertFalse(os.get_blocking(worker.stdin.fileno()))
            service.reconcile(sleeping)
            service.reconcile(always)
            service.reconcile(always)
            service.reconcile({USER: supervisor.Assignment(**ENTRY, idleSeconds=604800)})
            self.assertEqual(reader.read(64), b"0\n604800\n")
            worker.poll.return_value = 0
            service.reconcile(sleeping)
            launch.assert_called_once()
            self.assertTrue(worker.stdin.closed)
            launch.return_value, reader = self._worker()
            service.reconcile(always)
            self.assertEqual(reader.read(64), b"0\n")

    def test_full_pipe_retries_and_closed_pipe_does_not_force_restart(self):
        service, launch, reader = self._service()
        desired = {USER: supervisor.Assignment(**ENTRY, wake=True)}
        writer = launch.return_value.stdin
        os.set_blocking(writer.fileno(), False)
        writer.write(bytes(fcntl.fcntl(writer, fcntl.F_GETPIPE_SZ)))
        with patch.object(supervisor, "_kill_remaining") as kill:
            service.reconcile(desired)
            reader.read()
            service.reconcile(desired)
            self.assertEqual(reader.read(64), b"1800\n")
            reader.close()
            service.reconcile({USER: supervisor.Assignment(**ENTRY, idleSeconds=0)})
            launch.assert_called_once()
            kill.assert_not_called()

    def test_pairing_completion_keeps_worker_but_removal_kills_detached_sessions(self):
        service, launch, _ = self._service()
        # Simulate different sessions and a neighbour without ever signalling a host process.
        for pid, uid in ((20, 10002), (40, 10002), (50, 10003)):
            path = self.root / str(pid)
            path.mkdir()
            (path / "status").write_text(f"Uid:\t{uid}\t0\t0\t0\n")
        with (
            patch.object(supervisor, "other_processes", return_value=list(self.root.iterdir())),
            patch.object(os, "pidfd_open", side_effect=lambda pid: pid),
            patch.object(os, "close"),
            patch.object(signal, "pidfd_send_signal") as send,
        ):
            pending = supervisor.Assignment(**ENTRY, pairingToken="pending", wake=True)
            service.reconcile({USER: pending})
            service.reconcile({USER: supervisor.Assignment(**ENTRY)})
            launch.assert_called_once()
            send.assert_not_called()
            service.reconcile({})
        self.assertCountEqual(
            [call.args for call in send.call_args_list],
            [(20, signal.SIGKILL), (40, signal.SIGKILL)],
        )

    def test_worker_rejects_redirected_state_and_isolates_temporary_files(self):
        connection = ConnectionConfig(backendUrl=BACKEND, agentId=AGENT, allowInsecure=True)
        state = self.root / ".matoloop"
        state.symlink_to(self.root)
        with self.assertRaises(ValueError):
            integrated._configuration(self.root, connection)
        state.unlink()
        config = integrated._configuration(self.root, connection)
        tmp = str(self.root / "tmp")
        with patch.dict(os.environ, {"MATOLOOP_AGENT_INTEGRATED": "1", "TMPDIR": tmp}):
            runtime = LinuxPlatform().build_runtime(config, "test")
            self.assertEqual(temporary_directory(), f"{tmp}/mato-loop")
            self.assertEqual(runtime.process.execution_environment("/", None)["TMPDIR"], tmp)
            self.assertNotIn("administrator.run", runtime.operations)
            self.assertFalse(any(op.startswith("maintenance.") for op in runtime.operations))


@unittest.skipUnless(sys.platform == "linux" and os.getuid() == 0, "Root-owned ledger")
class ResetTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(supervisor, "HOME", self.root))
        self.fd = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, self.fd)
        self.home = self.root / "mato10002"
        self.home.mkdir(mode=0o700)
        os.chown(self.home, 10002, 10002)
        ledger = self.root / ".matoloop-uids.json"
        ledger.touch(mode=0o600)
        ledger.write_text(json.dumps({USER: 10002, str(uuid4()): {"uid": 10003, "name": "anna"}}))
        self.user = SimpleNamespace(
            pw_name=self.home.name, pw_uid=10002, pw_gid=10002, pw_dir=str(self.home)
        )
        self.group = SimpleNamespace(gr_name=self.home.name, gr_gid=10002, gr_mem=[])
        self.users, self.groups = [self.user], [self.group]
        self.enterContext(patch.object(supervisor.pwd, "getpwall", return_value=self.users))
        self.enterContext(patch.object(supervisor.grp, "getgrall", return_value=self.groups))
        self.enterContext(patch.object(supervisor, "other_processes", return_value=[]))
        self.kill = self.enterContext(
            patch.object(supervisor, "_kill_remaining", return_value=set())
        )
        self.command = self.enterContext(patch.object(supervisor, "_account_command"))
        self.launch = self.enterContext(patch.object(supervisor, "launch"))
        self.launch.return_value.stdin = None
        self.launch.return_value.poll.return_value = None
        self.service = supervisor.Supervisor(supervisor.Accounts(self.fd), BACKEND)
        self.desired = {USER: supervisor.Assignment(**RESET)}

    def test_sleeping_reset_drains_uid_and_replays_survive_crash_and_token_change(self):
        neighbour = self.root / "anna"
        neighbour.mkdir()
        keep = neighbour / "keep"
        keep.touch()
        nested = self.home / "work"
        nested.mkdir()
        (nested / "link").symlink_to(neighbour)
        (nested / "old").touch()
        os.chown(nested, 10002, 10002)
        nested.chmod(0)
        self.kill.return_value = {10002}
        self.service.reconcile(self.desired)
        self.kill.assert_called_once_with({10002})
        self.assertFalse(self.service.cleaning)
        self.command.assert_not_called()
        self.kill.return_value = set()
        self.service.reconcile(self.desired)
        self.assertEqual(self.service.cleaning[USER].wait(timeout=10), 0)

        def delete(command, *args):
            if command == "/usr/sbin/userdel":
                self.assertEqual(args, (self.home.name,))
                self.users.clear()
                self.groups.clear()  # userdel can remove the private group too.
            elif command == "/usr/sbin/groupdel":
                self.fail("Redundant group deletion")
            else:
                raise OSError("Interrupted after ledger replacement")

        self.command.side_effect = delete
        with self.assertLogs(supervisor.logger, level="ERROR"):
            self.service.reconcile(self.desired)
        self.assertFalse(self.home.exists())
        self.assertTrue(keep.exists())
        self.assertEqual(supervisor.Accounts(self.fd).by_user[USER].uid, 10004)
        self.command.side_effect = None
        for token in ("pending", "renewed"):
            restored = supervisor.Supervisor(supervisor.Accounts(self.fd), BACKEND)
            restored.reconcile({USER: supervisor.Assignment(**{**RESET, "pairingToken": token})})
            fresh = self.root / "viktor"
            self.assertEqual((fresh.stat().st_uid, fresh.stat().st_gid), (10004, 10004))
            marker = fresh / "new"
            if token == "pending":
                marker.touch()
            self.assertTrue(marker.exists())
        self.assertEqual(self.launch.call_count, 2)
        with self.assertLogs(supervisor.logger, level="ERROR"):
            restored.reconcile({USER: supervisor.Assignment(**{**RESET, "resetRevision": 1})})
        restored.reconcile({USER: supervisor.Assignment(**ENTRY)})
        self.assertTrue(marker.exists())
        self.assertIn(USER, restored.running)

    def test_recreated_container_can_reset_without_etc_or_worker(self):
        self.users.clear()
        self.groups.clear()
        self.service.reconcile(self.desired)
        self.assertEqual(self.service.cleaning[USER].wait(timeout=10), 0)
        self.service.reconcile(self.desired)
        self.kill.assert_not_called()
        self.assertEqual(self.launch.call_args.args[0].reset_revisions, {AGENT: 2})
        self.assertFalse(any(c.args[0].endswith("del") for c in self.command.call_args_list))

    def test_normal_pairing_keeps_home_and_live_reset_retries_private_group_cleanup(self):
        normal = {k: v for k, v in RESET.items() if k != "resetRevision"}
        self.service.reconcile({USER: supervisor.Assignment(**normal)})
        self.assertEqual(self.launch.call_args.args[0].uid, 10002)
        self.service.reconcile(self.desired)
        self.assertIn(USER, self.service.stopping)
        self.command.assert_not_called()
        self.launch.return_value.poll.return_value = 0
        self.service.reconcile(self.desired)
        self.assertEqual(self.service.cleaning[USER].wait(timeout=10), 0)

        def interrupted(command, name):
            self.assertEqual(name, self.home.name)
            if command == "/usr/sbin/userdel":
                self.users.clear()
            else:
                raise OSError("Group deletion interrupted")

        self.command.side_effect = interrupted
        with self.assertLogs(supervisor.logger, level="ERROR"):
            self.service.reconcile(self.desired)
        self.command.reset_mock()
        self.command.side_effect = lambda *args: self.groups.clear()
        restored = supervisor.Supervisor(supervisor.Accounts(self.fd), BACKEND)
        restored.reconcile(self.desired)
        self.command.assert_any_call("/usr/sbin/groupdel", self.home.name)
        self.assertEqual(self.launch.call_args.args[0].uid, 10004)

    def test_conflicts_and_nested_mounts_fail_before_stopping_live_worker(self):
        self.service.reconcile({USER: supervisor.Assignment(**ENTRY, wake=True)})
        with self.assertLogs(supervisor.logger, level="ERROR"):
            for entry, field, wrong in (
                (self.user, "pw_name", "other"),
                (self.user, "pw_dir", "/home/other"),
                (self.user, "pw_uid", 10003),
                (self.group, "gr_gid", 10003),
                (self.group, "gr_mem", ["other"]),
            ):
                with patch.object(entry, field, wrong):
                    self.service.reconcile(self.desired)
            mount = f"1 2 0:3 /other {self.home}/work/bind rw - ext4 /dev/sda rw\n"
            with patch.object(Path, "open", return_value=io.BytesIO(mount.encode())):
                self.service.reconcile(self.desired)
            self.home.rmdir()
            self.home.symlink_to(self.root)
            self.service.reconcile(self.desired)
        self.kill.assert_not_called()
        self.command.assert_not_called()
        self.assertIn(USER, self.service.running)

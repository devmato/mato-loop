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
        reserved = SimpleNamespace(gr_gid=10001, gr_name="browser")
        self.enterContext(patch.object(supervisor.grp, "getgrall", return_value=[reserved]))
        fd = os.open(self.root, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        first = supervisor.Accounts(fd)
        uid = first.prepare(USER)
        self.assertEqual(uid, 10002)
        self.assertEqual(stat.S_IMODE(first.path.stat().st_mode), 0o600)
        restored = supervisor.Accounts(fd)
        self.assertGreater(restored.prepare(str(uuid4())), uid)
        self.assertEqual(restored.prepare(USER), uid)
        home = self.root / f"mato{uid}"
        home.rmdir()
        home.symlink_to(self.root)
        with self.assertRaises(ValueError):
            restored.prepare(USER)
        self.assertEqual(self.root.stat().st_uid, 0)

    def test_launch_drops_privileges_and_never_inherits_control_secrets(self):
        assignment = supervisor.Assignment(**ENTRY, pairingToken="pending")
        with (
            patch.dict(os.environ, {"CONTROL": "private", "PYTHONPATH": "/untrusted"}),
            patch.object(subprocess, "Popen") as launch,
        ):
            supervisor.launch(10003, assignment, BACKEND)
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
        self.assertEqual(env["TMPDIR"], "/home/mato10003/tmp")

    def _worker(self):
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        reader = self.enterContext(os.fdopen(read_fd, "rb", buffering=0))
        writer = self.enterContext(os.fdopen(write_fd, "wb", buffering=0))
        return Mock(stdin=writer, poll=Mock(return_value=None)), reader

    def _service(self):
        accounts = SimpleNamespace(ids={USER: 10002}, prepare=Mock(return_value=10002))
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
            service.reconcile({USER: supervisor.Assignment(**ENTRY, wake=True)})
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

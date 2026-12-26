import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch


@unittest.skipUnless(sys.platform == "win32", "native Windows test")
class WindowsRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        from matoloop_agent.config import AgentConfig
        from matoloop_agent.filesystem_windows import WindowsFilesystem
        from matoloop_agent.process_windows import WindowsProcess

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / "workspace"
        self.home.mkdir()
        config_path = Path(self.temporary.name) / "config.json"
        config_path.write_text(json.dumps({"homeDirectory": str(self.home)}), encoding="utf-8")
        config = AgentConfig.load(config_path)
        self.config = config
        self.filesystem = WindowsFilesystem(config)
        self.process = WindowsProcess(config, self.filesystem)
        self.wire = self.home.as_posix()

    def test_grep_context_and_summary_modes(self) -> None:
        from matoloop_agent.search_windows import WindowsSearch

        search = WindowsSearch(self.filesystem)
        path = self.wire + "/note.txt"
        self.filesystem.write(path, "a\nhit hit\nb\nhit\nc\n", None)
        result = asyncio.run(search.grep(path, "hit", None, context=1))
        self.assertEqual([m["line"] for m in result["matches"]], [1, 2, 3, 4, 5])
        self.assertEqual([m["line"] for m in result["matches"] if m.get("context")], [1, 3, 5])
        counts = asyncio.run(search.grep(path, "hit", None, output_mode="count"))
        self.assertEqual(counts["counts"], [{"path": path, "count": 2}])
        files = asyncio.run(search.grep(path, "hit", None, output_mode="files_with_matches"))
        self.assertEqual(files["paths"], [path])
        self.filesystem.mkdir(self.wire + "/.GiT", False)
        hidden = self.wire + "/.GiT/note.txt"
        self.filesystem.write(hidden, "hit", None)
        excluded = asyncio.run(search.grep(hidden, "hit", None, output_mode="count"))
        self.assertEqual(excluded["counts"], [])

    def test_file_operations_and_no_follow(self) -> None:
        from matoloop_agent.errors import AgentError

        nested = self.wire + "/nested/inside"
        self.filesystem.mkdir(nested, True)
        self.assertEqual(self.filesystem.stat(nested)["kind"], "directory")
        self.assertIn(
            "nested", [entry["name"] for entry in self.filesystem.list(self.wire, 0, 10)["entries"]]
        )
        path = self.wire + "/note.txt"
        written = self.filesystem.write(path, "one\n", None)
        self.assertEqual(self.filesystem.read(path, 1, 10, 2000)["sha256"], written["sha256"])
        self.filesystem.edit(path, "one", "two", False, written["sha256"])
        self.assertIn("two", self.filesystem.read(path, 1, 10, 2000)["content"])
        revision = self.filesystem.read(path, 1, 10, 2000)["sha256"]
        self.filesystem.patch(
            f"*** Begin Patch\n*** Update File: {path}\n@@\n-two\n+three\n*** End Patch",
            {path: revision},
        )
        self.assertIn("three", self.filesystem.read(path, 1, 10, 2000)["content"])
        with self.assertRaises(AgentError):
            self.filesystem.write(path, "stale", written["sha256"])
        link = self.home / "alias.txt"
        try:
            link.symlink_to(self.home / "note.txt")
        except OSError:
            self.skipTest("Symlink creation is not permitted on this Windows account")
        self.assertEqual(self.filesystem.stat(link.as_posix())["kind"], "symlink")
        with self.assertRaises(AgentError):
            self.filesystem.read(link.as_posix(), 1, 10, 2000)

    def test_patch_move_with_changes_checks_destination(self) -> None:
        from matoloop_agent.errors import AgentError

        source, destination = self.wire + "/source.txt", self.wire + "/destination.txt"
        revision = self.filesystem.write(source, "old\r\n", None)["sha256"]
        self.filesystem.write(destination, "existing\r\n", None)
        text = (
            f"*** Begin Patch\n*** Update File: {source}\n*** Move to: {destination}\n"
            "-old\n+new\n*** End of File\n*** End Patch"
        )
        with self.assertRaises(AgentError) as caught:
            self.filesystem.patch(text, {source: revision})
        self.assertEqual(caught.exception.params["destination"], destination)
        self.assertEqual(caught.exception.params["causeCode"], "path.exists")
        self.assertEqual((self.home / "source.txt").read_bytes(), b"old\r\n")
        self.assertEqual((self.home / "destination.txt").read_bytes(), b"existing\r\n")
        self.filesystem.delete(destination, False)
        result = self.filesystem.patch(text, {source: revision})
        self.assertEqual((self.home / "destination.txt").read_bytes(), b"new\r\n")
        self.assertFalse((self.home / "source.txt").exists())
        self.assertEqual(
            result["files"][0]["sha256"],
            self.filesystem.read(destination, 1, 10, 2000)["sha256"],
        )

        self.filesystem.delete(destination, False)
        self.filesystem.write(source, "old\r\n", None)
        write = self.filesystem.write

        def replace_after_write(*args):
            result = write(*args)
            replacement = self.home / "replacement.txt"
            replacement.write_bytes(b"external\r\n")
            replacement.replace(self.home / "source.txt")
            return result

        with patch.object(self.filesystem, "write", side_effect=replace_after_write):
            with self.assertRaises(AgentError):
                self.filesystem.patch(text, {source: revision})
        self.assertEqual(
            ((self.home / "source.txt").read_bytes(), (self.home / "destination.txt").exists()),
            (b"external\r\n", False),
        )

    def test_installer_mutex_blocks_agent_admission_and_script_parses(self) -> None:
        import hashlib

        from matoloop_agent.platform_windows import WindowsPlatform

        root = self.config.data_dir.parent
        name = (
            "Global\\MatoLoopAgentInstaller-"
            + hashlib.sha256(str(root).lower().rstrip("\\/").encode()).hexdigest()
        )
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        installer_path = str(installer).replace("'", "''")
        script = (
            "$tokens=$null; $errors=$null; "
            f"[Management.Automation.Language.Parser]::ParseFile('{installer_path}', "
            "[ref]$tokens, [ref]$errors) | Out-Null; "
            "if ($errors.Count) {throw ($errors | Out-String)}; "
            f"$mutex=[Threading.Mutex]::new($false, '{name}'); "
            "$mutex.WaitOne() | Out-Null; [Console]::WriteLine('locked'); "
            "[Console]::In.ReadLine() | Out-Null; $mutex.ReleaseMutex(); $mutex.Dispose()"
        )
        process = subprocess.Popen(
            [self.process.shell, "-NoProfile", "-Command", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            with patch.object(WindowsPlatform, "_maintenance_available", return_value=True):
                self.assertTrue(WindowsPlatform().maintenance_running(self.config))
        finally:
            process.communicate("release\n", timeout=10)
        self.assertEqual(process.returncode, 0)

    def test_powershell_inspection_and_revision(self) -> None:
        read = self.process.inspect_shell("Get-Content ./note.txt", self.wire)
        self.assertEqual(read["classification"], "read")
        self.assertIn(self.wire + "/note.txt", [target["path"] for target in read["targets"]])
        write = self.process.inspect_shell("Set-Content ./note.txt two", self.wire)
        self.assertEqual(write["classification"], "write")
        for command, categories in (
            ("Get-Content ./note.txt", ["read"]),
            ("Set-Content ./note.txt two", ["write"]),
            ("Remove-Item ./note.txt", ["delete"]),
            ("Clear-Content ./note.txt", ["delete"]),
            ("rmdir ./old", ["delete"]),
            ("Set-Content ./new.txt two; Remove-Item ./note.txt", ["write", "delete"]),
            ("git clean -n", ["read"]),
            ("git clean -- -n", ["delete"]),
            ("git branch -qD old", ["delete"]),
            ("git push --delete origin old", ["write", "delete"]),
        ):
            with self.subTest(command=command):
                self.assertEqual(
                    self.process.inspect_shell(command, self.wire)["requiredCategories"], categories
                )
        executable = self.home / "OdooPrototype.exe"
        executable.write_bytes(b"")
        process_command = (
            f"Start-Process -FilePath '{executable}' "
            "-ArgumentList '--urls','http://127.0.0.1:5137' "
            f"-WorkingDirectory '{self.home}'"
        )
        process_inspection = self.process.inspect_shell(process_command, self.wire)
        self.assertEqual(process_inspection["classification"], "write")
        self.assertEqual(
            [target["path"] for target in process_inspection["targets"]],
            [executable.as_posix(), self.home.as_posix()],
        )
        web_inspection = self.process.inspect_shell(
            "Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:5137/kunden' -TimeoutSec 3",
            self.wire,
        )
        self.assertEqual(web_inspection["classification"], "write")
        self.assertEqual(web_inspection["targets"], [])

        (self.home / "logs").mkdir()
        (self.home / "request.txt").write_text("test", encoding="utf-8")
        relative_targets = self.process.inspect_shell(
            "Start-Process OdooPrototype.exe -WorkingDirectory logs "
            "-RedirectStandardOutput:process.log; "
            "Invoke-WebRequest -UseBasicParsing -Uri 'https://example.invalid' "
            "-InFile request.txt -OutF response.txt",
            self.wire,
        )
        self.assertEqual(
            {target["path"] for target in relative_targets["targets"]},
            {
                (self.home / path).as_posix()
                for path in (
                    "OdooPrototype.exe",
                    "logs",
                    "process.log",
                    "request.txt",
                    "response.txt",
                )
            },
        )

        async def execute():
            chunks = []

            async def stream(channel, text):
                chunks.append((channel, text))

            result = await self.process.exec(
                current_directory=self.wire,
                command=(
                    "Write-Output 'Windows ready'; "
                    "[Console]::WriteLine(('{0}|{1}|{2}|{3}|{4}' -f "
                    "$env:SystemDrive, $env:ProgramFiles, ${env:ProgramFiles(x86)}, "
                    "${env:CommonProgramFiles(x86)}, $env:HOST_SECRET))"
                ),
                timeout=10,
                stream=stream,
            )
            self.assertEqual(result["exitCode"], 0, chunks)
            self.assertIn("Windows ready", "".join(text for _, text in chunks))
            self.assertIn(
                "D:|C:\\Program Files|C:\\Program Files (x86)|C:\\Common Files (x86)|",
                "".join(text for _, text in chunks).strip().splitlines(),
            )

        with patch.dict(
            os.environ,
            {
                "SystemDrive": "D:",
                "CommonProgramFiles(x86)": "C:\\Common Files (x86)",
                "ProgramFiles": "C:\\Program Files",
                "ProgramFiles(x86)": "C:\\Program Files (x86)",
                "HOST_SECRET": "not-inherited",
            },
        ):
            asyncio.run(execute())

    def test_powershell_inspection_timeout_blocks_execution(self) -> None:
        from matoloop_agent.errors import AgentError

        with (
            patch(
                "matoloop_agent.process_windows.subprocess.run",
                side_effect=subprocess.TimeoutExpired(self.process.shell, 15),
            ),
            patch("asyncio.create_subprocess_exec") as launch,
            self.assertRaises(AgentError) as caught,
        ):
            asyncio.run(
                self.process.exec(
                    current_directory=self.wire,
                    command="Write-Output 'not run'",
                    timeout=10,
                    stream=AsyncMock(),
                )
            )
        self.assertEqual((caught.exception.code, launch.call_count), ("process.unavailable", 0))

    def test_detached_child_does_not_hold_shell_output_open(self) -> None:
        async def execute():
            pid_file = self.home / "child.pid"
            executable = sys.executable.replace("'", "''")
            try:
                # Inherit the shell's pipes without making PowerShell wait on a native pipeline.
                with patch.object(self.process, "inspect_shell"):
                    result = await self.process.exec(
                        current_directory=self.wire,
                        command=(
                            f"$child = Start-Process -FilePath '{executable}' "
                            "-ArgumentList '-c \"import time; time.sleep(30)\"' "
                            "-NoNewWindow -PassThru -ErrorAction Stop; "
                            "Set-Content -LiteralPath child.pid -Value $child.Id "
                            "-Encoding Ascii -NoNewline -ErrorAction Stop"
                        ),
                        timeout=10,
                        stream=AsyncMock(),
                    )
                self.assertEqual(
                    (result["exitCode"], result["timedOut"], result["stdoutTruncated"]),
                    (0, False, True),
                )
            finally:
                if pid_file.exists():
                    subprocess.run(
                        ["taskkill", "/PID", pid_file.read_text(), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                        timeout=10,
                    )

        asyncio.run(execute())

    def test_shell_exit_bounds_blocked_output_delivery(self) -> None:
        async def execute():
            async def stream(channel, text):
                await asyncio.Event().wait()

            result = await self.process.exec(
                current_directory=self.wire,
                command="Write-Output 'pending output'",
                timeout=10,
                stream=stream,
            )
            self.assertEqual(
                (result["exitCode"], result["timedOut"], result["stdoutTruncated"]),
                (0, False, True),
            )

        asyncio.run(execute())

    def test_pairing_state_is_protected_by_windows_dpapi(self) -> None:
        from pydantic import SecretStr

        from matoloop_agent.credentials import CredentialState
        from matoloop_agent.credentials_windows import WindowsCredentialStore

        state = CredentialState(
            version=1,
            backendUrl="wss://example.test/api/execution-agents/connect",
            agentId="2ea504cc-e3c6-4e0d-aa05-080328100fe8",
            accessKey=SecretStr("private-access-key"),
            lastPairingTokenHash="a" * 64,
        )
        with WindowsCredentialStore(Path(self.temporary.name)) as store:
            store.save(state)
            self.assertEqual(store.load().access_key.get_secret_value(), "private-access-key")
        self.assertNotIn(
            b"private-access-key",
            (Path(self.temporary.name) / "agent-state" / "credential.dat").read_bytes(),
        )

    def test_mutation_stays_in_original_parent_after_path_swap(self) -> None:
        from matoloop_agent import windows_handles

        original = self.home / "project"
        original.mkdir()
        moved = self.home / "original-project"
        staged_file = windows_handles.staged_file

        @contextmanager
        def swap_then_publish(parent, name, *, replace):
            original.rename(moved)
            original.mkdir()
            with staged_file(parent, name, replace=replace) as handle:
                yield handle

        with patch.object(windows_handles, "staged_file", side_effect=swap_then_publish):
            self.filesystem.write((original / "result.txt").as_posix(), "bounded", None)
        self.assertEqual((moved / "result.txt").read_text(), "bounded")
        self.assertFalse((original / "result.txt").exists())

    def test_credential_reader_waits_for_pairing_lock(self) -> None:
        from matoloop_agent.credentials_windows import WindowsCredentialStore

        script = (
            "import sys; from pathlib import Path; "
            "from matoloop_agent.credentials_windows import WindowsCredentialStore; "
            "print('ready', flush=True)\n"
            "with WindowsCredentialStore(Path(sys.argv[1])): pass\n"
        )
        with WindowsCredentialStore(self.config.data_dir):
            process = subprocess.Popen(
                [sys.executable, "-c", script, str(self.config.data_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                process.stdout.readline()
                time.sleep(11)
            except BaseException:
                process.kill()
                process.communicate()
                raise
        try:
            _, stderr = process.communicate(timeout=15)
            self.assertEqual(process.returncode, 0, stderr)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_delete_uses_the_opened_file_after_parent_swap(self) -> None:
        from matoloop_agent import windows_handles

        original = self.home / "project"
        original.mkdir()
        (original / "remove.txt").write_text("original", encoding="utf-8")
        moved = self.home / "original-project"
        child = windows_handles.child

        @contextmanager
        def swap_then_open(parent, name, **kwargs):
            if name == "remove.txt":
                original.rename(moved)
                original.mkdir()
                (original / "remove.txt").write_text("replacement", encoding="utf-8")
            with child(parent, name, **kwargs) as handle:
                yield handle

        with patch.object(windows_handles, "child", side_effect=swap_then_open):
            self.filesystem.delete((original / "remove.txt").as_posix(), False)
        self.assertFalse((moved / "remove.txt").exists())
        self.assertEqual((original / "remove.txt").read_text(), "replacement")

    def test_read_uses_the_opened_parent_after_path_swap(self) -> None:
        from matoloop_agent import windows_handles

        original = self.home / "project"
        original.mkdir()
        (original / "note.txt").write_text("approved", encoding="utf-8")
        moved = self.home / "original-project"
        child = windows_handles.child

        @contextmanager
        def swap_before_leaf(parent, name, **kwargs):
            if name == "note.txt":
                original.rename(moved)
                original.mkdir()
                (original / "note.txt").write_text("wrong target", encoding="utf-8")
            with child(parent, name, **kwargs) as handle:
                yield handle

        with patch.object(windows_handles, "child", side_effect=swap_before_leaf):
            content = self.filesystem.read((original / "note.txt").as_posix(), 1, 10, 2000)
        self.assertIn("approved", content["content"])
        self.assertNotIn("wrong target", content["content"])

    def test_installer_home_alias_does_not_overwrite_powershell_home(self) -> None:
        root = Path(self.temporary.name) / "matoloop-agent"
        root.mkdir()
        (root / "install.json").write_text(
            json.dumps({"source": "source", "homeDirectory": "workspace"}), encoding="utf-8"
        )
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(installer),
                "status",
                "-Home",
                "workspace",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env={**os.environ, "LOCALAPPDATA": self.temporary.name},
        )
        self.assertIn("Home: workspace", result.stdout)

    def test_installer_elevation_rejects_another_account(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$tokens=$null; $errors=$null; "
                "$ast=[Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_INSTALLER, [ref]$tokens, [ref]$errors); "
                "$definition=$ast.Find({ param($node) "
                "$node -is [Management.Automation.Language.FunctionDefinitionAst] "
                "-and $node.Name -eq 'Register-AgentTasks' }, $true); "
                ". ([ScriptBlock]::Create($definition.Extent.Text)); "
                "Register-AgentTasks -InstallationRoot $env:TEST_ROOT -ExpectedUserSid 'S-1-0-0'",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env={
                **os.environ,
                "TEST_INSTALLER": str(installer),
                "TEST_ROOT": self.temporary.name,
            },
        )
        self.assertIn("Elevation must use the installing Windows account", result.stderr)

    def test_unified_status_finds_both_supported_agent_locations_offline(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install.ps1"
        root = Path(self.temporary.name) / "MatoLoop/agent"
        root.mkdir(parents=True)
        (root / ".managed-by-matoloop-agent").touch()
        (root / "install.json").write_text(json.dumps({"packageRevision": "a" * 40}))
        for location in (root, Path(self.temporary.name) / "matoloop-agent"):
            if location != root:
                root.rename(location)
            result = subprocess.run(
                [
                    self.process.shell,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(installer),
                    "status",
                    "--agent",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                env={**os.environ, "LOCALAPPDATA": self.temporary.name},
            )
            self.assertIn(f"package {'a' * 40} ({location})", result.stdout, result.stderr)
            self.assertIn("Pairing: Not paired", result.stdout)

    def test_unified_source_preserves_unadopted_agent(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install.ps1"
        root = Path(self.temporary.name) / "matoloop-agent"
        root.mkdir()
        (root / ".managed-by-matoloop-agent").touch()
        state = root / "install.json"
        original = json.dumps({"packageRevision": "a" * 40})
        state.write_text(original)
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(installer),
                "source",
                "local",
                "--agent",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            env={**os.environ, "LOCALAPPDATA": self.temporary.name},
        )
        self.assertIn("adopt --agent", result.stderr)
        self.assertEqual(state.read_text(), original)

    def test_uninstall_accepts_only_the_internal_uv_python_junction(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        root = Path(self.temporary.name) / "MatoLoop/agent"
        target = root / "tools/python/cpython-3.13.12-windows-x86_64-none"
        target.mkdir(parents=True)
        link = target.with_name("cpython-3.13-windows-x86_64-none")
        (root / ".managed-by-matoloop-agent").touch()
        (root / "install.json").write_text(json.dumps({"homeDirectory": str(self.home)}))
        sentinel = self.home / "keep.txt"
        sentinel.touch()
        for destination in (self.home, target):
            result = subprocess.run(
                [
                    self.process.shell,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "function Get-ScheduledTask {}; "
                    "function Unregister-ScheduledTask { throw 'Unexpected task' }; "
                    "New-Item -ItemType Junction -Path $env:LINK -Target $env:TARGET "
                    "-ErrorAction Stop | Out-Null; "
                    "& $env:TEST_INSTALLER uninstall -Yes -Purge; exit $LASTEXITCODE",
                ],
                env={
                    **os.environ,
                    "LOCALAPPDATA": self.temporary.name,
                    "TEST_INSTALLER": str(installer),
                    "LINK": str(link),
                    "TARGET": str(destination),
                },
                capture_output=True,
                text=True,
                timeout=30,
            )
            if destination == self.home:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(link.name, result.stderr)
                link.rmdir()
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(root.exists())
            self.assertTrue(sentinel.exists())

    def test_installer_preserves_unexpanded_user_path_and_registry_type(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        # Redirect HKCU only inside the child process; never edit the user's real PATH.
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$ErrorActionPreference='Stop'; $tokens=$null; $errors=$null; "
                "$ast=[Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_INSTALLER, [ref]$tokens, [ref]$errors); "
                "$ast.FindAll({ param($node) "
                "$node -is [Management.Automation.Language.FunctionDefinitionAst] "
                "-and $node.Name -eq 'Remove-LegacyCommandPath' "
                "}, $true) | ForEach-Object { . ([ScriptBlock]::Create($_.Extent.Text)) }; "
                "$ast=[Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_SETUP, [ref]$tokens, [ref]$errors); "
                "if ($errors) { throw 'Invalid setup syntax' }; "
                "$ast.FindAll({ param($node) "
                "$node -is [Management.Automation.Language.FunctionDefinitionAst] "
                "-and $node.Name -eq 'Update-CommandPath' "
                "}, $true) | ForEach-Object { . ([ScriptBlock]::Create($_.Extent.Text)) }; "
                "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
                'public static class TestRegistry { [DllImport("advapi32.dll")] '
                "public static extern int RegOverridePredefKey(IntPtr key, IntPtr target); }'; "
                "$name='Software\\MatoLoop-Tests\\'+[Guid]::NewGuid().ToString('N'); "
                "$key=[Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($name); "
                "$environment=$key.CreateSubKey('Environment'); "
                "$environment.SetValue('Path',"
                "'%MATOLOOP_PATH_TEST_HOME%\\bin;C:\\agent\\bin;C:\\existing', "
                "[Microsoft.Win32.RegistryValueKind]::ExpandString); $environment.Dispose(); "
                "try { "
                "if ([TestRegistry]::RegOverridePredefKey([IntPtr](-2147483647), "
                "$key.Handle.DangerousGetHandle()) -ne 0) { throw 'Registry isolation failed' }; "
                "$commandDirectory='C:\\agent\\bin'; Remove-LegacyCommandPath; "
                "function Send-PathChange {}; "
                "$commands=@{path=$null}; $bin='C:\\old-tool\\bin'; Update-CommandPath; "
                "if ($commands.path) { throw 'Claimed a pre-existing PATH entry' }; "
                "$bin=Join-Path $env:TEMP $name; Update-CommandPath; Update-CommandPath; "
                "if ($commands.path -ne $bin) { throw 'Missing PATH registration' }; "
                "Update-CommandPath -Remove; "
                "$environment=$key.OpenSubKey('Environment'); "
                "@{value=$environment.GetValue('Path',$null, "
                "[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames); "
                "kind=$environment.GetValueKind('Path')} | ConvertTo-Json -Compress; "
                "$environment.Dispose() "
                "} finally { "
                "[void][TestRegistry]::RegOverridePredefKey("
                "[IntPtr](-2147483647), [IntPtr]::Zero); "
                "$key.Dispose(); [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($name) }",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
            env={
                **os.environ,
                "TEST_INSTALLER": str(installer),
                "TEST_SETUP": str(installer.with_name("install.ps1")),
                "MATOLOOP_PATH_TEST_HOME": "C:\\old-tool",
            },
        )
        self.assertEqual(
            json.loads(result.stdout),
            {"value": "%MATOLOOP_PATH_TEST_HOME%\\bin;C:\\existing", "kind": 2},
        )

    def test_installer_rollback_preserves_error_when_the_task_is_missing(self) -> None:
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$ErrorActionPreference='Stop'; $tokens=$null; $errors=$null; "
                "$ast=[Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_INSTALLER, [ref]$tokens, [ref]$errors); "
                "$activation=$ast.Find({ param($node) "
                "$node -is [Management.Automation.Language.TryStatementAst] "
                "-and $node.Body.Statements[0].Extent.Text -like "
                "'[[]IO.File]::WriteAllText($configFile,*' }, $true); "
                "function Stop-Agent {}; function Save-State {}; function Task { $null }; "
                "function Start-ScheduledTask { throw 'Task not found' }; "
                "$existing=$true; $previousConfig=$null; $previousInstaller=$null; "
                "$configFile=Join-Path $env:TEST_ROOT 'config.json'; "
                "try { & ([ScriptBlock]::Create(\"try { throw 'Startup denied' } catch \" "
                "+ $activation.CatchClauses[0].Body.Extent.Text)) } "
                "catch { Write-Output $_.Exception.Message }",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
            env={
                **os.environ,
                "TEST_INSTALLER": str(installer),
                "TEST_ROOT": self.temporary.name,
            },
        )
        self.assertEqual(result.stdout.strip(), "Startup denied")

    def test_installer_early_failure_preserves_a_caller_snapshot_directory(self) -> None:
        sentinel = self.home / "keep.txt"
        sentinel.write_text("User data", encoding="utf-8")
        root = Path(self.temporary.name) / "installation"
        root.mkdir()
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        # Run the real preparation block without installing tools or touching Scheduled Tasks.
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$ErrorActionPreference='Stop'; $tokens=$null; $errors=$null; "
                "$ast=[Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_INSTALLER, [ref]$tokens, [ref]$errors); "
                "if ($errors) { throw 'Invalid installer syntax' }; "
                "$start=$ast.Find({ param($node) "
                "$node -is [Management.Automation.Language.AssignmentStatementAst] "
                "-and $node.Left.Extent.Text -eq '$env:VIRTUAL_ENV' }, $true).Extent.StartOffset; "
                "$end=$ast.Find({ param($node) "
                "$node -is [Management.Automation.Language.TryStatementAst] "
                "-and $node.Body.Statements[0].Extent.Text -like '$python = & $uv python find*' "
                "}, $true).Extent.EndOffset; "
                "$root=$env:TEST_ROOT; $newVenv=Join-Path $root 'venv'; "
                "$installer=Join-Path $root 'installer.ps1'; $previousInstaller=$null; "
                "$managedSource=$false; $checkout=$null; $snapshot=$env:TEST_KEEP; "
                "function Fail($message) { throw $message }; "
                "$uv={ $global:LASTEXITCODE=1 }; "
                "try { & ([ScriptBlock]::Create("
                "$ast.Extent.Text.Substring($start, $end-$start))) } "
                "catch { if ($_.Exception.Message -ne 'Could not find private Python.') "
                "{ throw }; exit 0 }; "
                "throw 'Expected private Python lookup to fail'",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "TEST_INSTALLER": str(installer),
                "TEST_ROOT": str(root),
                "TEST_KEEP": str(self.home),
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(sentinel.exists())

    def test_installer_finds_private_git_without_git_on_path(self) -> None:
        root = Path(self.temporary.name) / "agent root"
        executable = root / "tools/git/cmd/git.exe"
        executable.parent.mkdir(parents=True)
        executable.touch()
        installer = Path(__file__).parents[3] / "scripts/install-matoloop-agent.ps1"
        result = subprocess.run(
            [
                self.process.shell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$ErrorActionPreference='Stop'; $tokens=$null; $errors=$null; "
                "$ast=[System.Management.Automation.Language.Parser]::ParseFile("
                "$env:TEST_INSTALLER, [ref]$tokens, [ref]$errors); "
                "if ($errors) { throw 'Invalid installer syntax' }; "
                "$definition=$ast.Find({ param($node) "
                "$node -is [System.Management.Automation.Language.FunctionDefinitionAst] "
                "-and $node.Name -eq 'Resolve-Git' }, $true); "
                ". ([ScriptBlock]::Create($definition.Extent.Text)); "
                "$root=$env:TEST_ROOT; function Fail($message) { throw $message }; Resolve-Git",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
            env={
                **os.environ,
                "PATH": "",
                "TEST_ROOT": str(root),
                "TEST_INSTALLER": str(installer),
            },
        )
        self.assertEqual(result.stdout.strip(), str(executable))

    def test_maintenance_handoff_uses_only_a_fixed_task_and_bounded_job(self) -> None:
        from matoloop_agent.platform_windows import WindowsPlatform

        platform = WindowsPlatform()
        process = AsyncMock()
        process.returncode = 0
        with (
            patch.object(platform, "_maintenance_available", return_value=True),
            patch(
                "matoloop_agent.platform_windows.asyncio.create_subprocess_exec",
                return_value=process,
            ) as start,
        ):
            asyncio.run(
                platform.start_maintenance(
                    self.config,
                    "update",
                    "2ea504cc-e3c6-4e0d-aa05-080328100fe8",
                    None,
                    "a" * 40,
                )
            )
        self.assertEqual(
            json.loads((self.config.data_dir / "maintenance-request.json").read_text()),
            {
                "action": "update",
                "jobId": "2ea504cc-e3c6-4e0d-aa05-080328100fe8",
                "revision": "a" * 40,
            },
        )
        self.assertIn(
            "Start-ScheduledTask -TaskName 'MatoLoop Agent Maintenance'", start.call_args.args[-1]
        )

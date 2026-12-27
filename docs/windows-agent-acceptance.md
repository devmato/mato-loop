# Native Windows Agent acceptance

The backend with Windows path support must run before pairing the Windows Agent.
Test a published backend containing commit-based Agent setup. The downloaded
installer selects that backend's exact commit; no branch option is needed. For
local development, run `scripts\install-matoloop-agent.ps1 -FromSource` from the intended checkout.
Run the installer as a regular user under the intended task account. Approve the
UAC request for task registration using that same Windows account; switching to
another administrator account is rejected. Internet access and access to the repository are needed for a fresh
standalone installation. Only source installs require Git for version stamping.

## Unified setup on a disposable x64 Windows VM

1. As a normal user run the copied Windows command from **Computer hinzufügen**.
   Choose **Install** and **Desktop + Agent**. Check the instance and automatic sources,
   then press Enter at **Proceed? [y/N]**. Verify that no package, directory or task was created.
   Repeat and confirm with `y`. Alternatively run `powershell.exe -NoProfile -ExecutionPolicy Bypass -File
   .\scripts\install.ps1 install --all --from-github --instance-url URL`.
   Before task registration, `install --agent --instance-url URL --yes` must fail without UAC
   or password prompts. Repeat after interactive registration to check unattended operation.
   Over SSH the action menu should target only Agent unless an explicit component overrides it. Check that
   `%LOCALAPPDATA%\MatoLoop` contains `bin\matoloop-agent.cmd`, `bin\matoloop.cmd`, `agent` and `desktop`.
   In fresh CMD and PowerShell windows, verify `matoloop-agent` opens the same menu.
   Confirm `Pair agent` is offered when unpaired, failed pairing offers a retry and
   `matoloop-agent pair` uses the saved server. On existing installations the Agent stays in
   `%LOCALAPPDATA%\matoloop-agent`; two Agent roots must stop setup.
2. Set `$cli = "$env:LOCALAPPDATA\MatoLoop\bin\matoloop-agent.cmd"`. Run `& $cli status`
   offline. Quit Desktop and run `& $cli update --all`. Verify one backend target,
   a matching Agent SHA and Desktop build, and refusal to downgrade Desktop.
   Invalid package checksums and network failures must never trigger a build.
   For an in-app update, disconnect the helper before `restart` and before
   `activate` in separate runs. Each cancellation must discard the download
   without changing the app, CLI or metadata. A changed target must block
   restart. On success check that NSIS waits for Desktop to quit, the app
   reopens once, and `status` and the saved uninstaller hash match the new build.
   After an external NSIS update, `status` must flag a changed uninstaller or
   build instead of reporting the stale version from `desktop-install.json`.
   Neither `update` nor `uninstall` may run an unknown uninstaller. Verify the
   installation independently before removing it via Windows Settings, then
   retry `install --desktop`. Linked trees and foreign tasks must be rejected.
3. Desktop requires a published NSIS installer. For Agent only, `& $cli update
   --agent --build-local` requires `uv` on PATH and builds a temporary checkout
   of the exact official commit. Test refusal of a fork-only SHA. Subsequent
   updates retain this preference until `--from-github`. For local edits run
   `& $cli install --agent --from-source --instance-url URL` from the checkout
   root; repeat `--from-source` explicitly on updates.
4. Run `& $cli uninstall --desktop` and check Windows removes the per-user app
   through NSIS, not the Electron profile under `%APPDATA%`. Check that Agent
   pairing and `& $cli status --agent` still work. `& $cli uninstall --agent`
   keeps configuration, data and the external workspace. Reinstall and repeat
   with `--purge` **only on disposable data**: this also removes local Agent
   data and pairing, never the external workspace or Desktop profile. The last
   removal cleans up the CLI and only a PATH entry added by setup. Check that the
   internal uv Python 3.13 junction does not block removal, but an external target
   is rejected before stopping tasks or removing files.

## Adopt or change sources without reinstalling

1. Use a current trusted checkout and `powershell.exe -NoProfile -ExecutionPolicy
   Bypass -File .\scripts\install.ps1 adopt --agent` to take over a native installation
   explicitly. Verify that only the controller and metadata change. Existing tasks,
   runtime, account, pairing, existing PATH entries and workspace must stay intact. Test both a package
   and a clean managed source snapshot. A development checkout, dirty snapshot, missing
   marker, foreign task or unsafe ACL must be rejected. Use the original checkout and
   `-FromSource` for a development installation.
2. Quit Desktop. Run `adopt --desktop --instance-url URL` for the same published
   version as the installed per-user NSIS build. Only `MatoLoop\desktop`,
   `Programs\MatoLoop` and `Programs\matoloop-desktop` under `%LOCALAPPDATA%` are
   eligible. Adoption requires a trusted system installation of 7-Zip in Program Files.
   Setup downloads and verifies the official NSIS installer, extracts it without running
   it, and compares the entire tree including the uninstaller. Check that changing a
   single file blocks adoption. If verification is impossible, keep managing the old
   installation separately. Do not execute an unverified uninstaller.
3. Disconnect the network. Run `& $cli source`, `& $cli source local --agent`,
   `& $cli source github --desktop` and `& $cli status`. Confirm both preferences
   independently and verify the installed versions have not changed. With Desktop
   installed, `& $cli source local --all` must reject both changes. Reset preferences
   with `& $cli source auto`. Automatic uses the official packages on Windows.
   Only a subsequent update may download, build or activate a new version.

## Standalone Agent and lifecycle

Use the full path to `bin\matoloop-agent.cmd` under the selected Agent root
wherever `matoloop-agent` is shown below. The installer checks the new Agent executable before activating it. Shared
filesystem helpers must remain importable on Windows; the Linux `renameat2`
binding is loaded only on Linux.

1. Install with `powershell.exe -NoProfile -ExecutionPolicy Bypass -File
   C:\path\to\checkout\scripts\install-matoloop-agent.ps1 -Source
   C:\path\to\checkout -InstanceUrl https://your-matoloop-host`.
   Enter the installing account's password (not its Windows Hello PIN) at the
   masked prompt in the task registration window. Cancelling UAC or an incorrect
   password must report the original error. Interactive pairing supplies the backend
   URL; failure must leave the installation intact for `matoloop-agent pair` to retry.
   Confirm that a plain `update` does not replace this local source install with a package.
   Also test the downloaded installer on an x64 machine without Git in `PATH`.
   Confirm the package matches the Agent target SHA without installing private Git.
2. Run `matoloop-agent status`. Verify
   `Get-ScheduledTask -TaskName 'MatoLoop Agent'` is running and the home is
   `%USERPROFILE%\mato-loop-agent\workspace` (or the chosen external directory).
   The user PATH, existing `%JAVA_HOME%` references and registry type must remain unchanged.
3. Run the native tests with the active environment from `install.json`:
   `$state = Get-Content "$env:LOCALAPPDATA\MatoLoop\agent\install.json" | ConvertFrom-Json;`
   `& (Join-Path $state.activeVenv 'Scripts\python.exe') -m unittest discover
   -s C:\path\to\checkout\apps\matoloop-agent\tests -p test_windows_runtime.py -v`.
4. If pairing was skipped during installation, create a computer in
   **Einstellungen > Computer** and run `matoloop-agent pair`. Enter the
   displayed computer ID and pairing token; the backend URL must not need to be
   entered again. Confirm the platform is `win32` and system info says Windows.
   Keep the startup task running during pairing: it must wait for the credential
   lock and connect after pairing completes, without requiring a manual restart.
5. Select the Windows workspace. Browse and create a folder, create/edit/read a
   UTF-8 file, search it, upload/download it, and use an approved PowerShell
   `Get-Content` and `Set-Content` command. Confirm `C:/` breadcrumbs and
   outside-workspace approvals. The native tests also reject file symlinks.
6. Restart Windows **without signing in** and check that the task becomes
   running and the computer reconnects. Change the backend image to a newer supported
   commit and use **Einstellungen > Computer > Agent aktualisieren**; also test a backward transition.
   Verify the maintenance result becomes completed, the Agent reconnects, and the
   pairing and workspace stay intact. `MatoLoop Agent Maintenance` must run independently
   of the boot-time Agent task and return to Ready when the update finishes.
   On a legacy managed snapshot, verify that the first package-aware `update`
   sets `packageRevision` to the Agent target SHA. Check both local and portal updates
   without system Git and verify that neither downloads private Git.
   Verify `matoloop-agent --help` after updates. The current bootstrap must repair
   missing tasks even when targeting an older installer. A blocked launcher write
   must fail before stopping the existing Agent. Local checkout edits must remain
   untouched. An unavailable target commit must report failure, not success.
7. Run `uninstall`; confirm the workspace and pairing data remain. Repeat an
   installation and run `uninstall -Purge`; confirm the managed directory is
   removed while the workspace remains. Both modes remove private Git, the CLI
   launcher, and only the old installer's own legacy PATH entry if present.
8. For an installation made by the previous published installer, update through the
   WebUI and rerun downloaded setup once. After restarting the terminal, verify
   `matoloop-agent status` without losing pairing or the workspace.
9. Create a Browser integration for the Windows computer and use **Browser einrichten**.
   Verify setup output streams without an administrator prompt and status becomes ready.
   Open **Control Center > Browser**, load an app served by this computer, and exercise
   typing, screenshots, uploads and downloads. Open a second chat and confirm website
   logins are not shared. Close the browsers, update the Agent, and verify browser support
   is retained. A failed Chromium probe must leave the previous Agent active.
   Run the automated browser regression in a disposable Python environment for the
   intended checkout, with `PLAYWRIGHT_BROWSERS_PATH` pointing to a separate disposable
   directory. It exercises package setup; do not use the running Agent's environment
   or browser installation:
   `python -m unittest discover -s apps\matoloop-agent\tests -p test_windows_browser.py -v`.

Do not treat the native Windows behavior as verified until these steps pass on
the target Windows installation. Linux Docker tests exercise protocol and
backend compatibility but cannot run Windows APIs or Scheduled Tasks.

Filesystem RPCs traverse directories through no-reparse handles and perform
file mutations relative to those handles. Relative renames use
`NtSetInformationFile` with `FILE_RENAME_INFORMATION` and the open destination
directory handle. Recursive directory creation reopens an existing directory
handle with an empty relative name instead of `"."`. Native tests swap a parent
directory after opening its parent handle but before opening the leaf file, and
check that only the originally opened directory is used for reads, writes and
deletes. Windows rejects parent-directory renames while a leaf file is open.
This Windows-specific behavior still needs to pass
on the target VM before the no-follow contract can be considered verified.

# Computer maintenance

## Computer management and version comparison

The Computer overview is a table of names, operating systems, reported Agent
versions, connectivity, and maintenance outcomes. The default computer is marked
under its name. Names and settings buttons open the shared management dialog on
**Übersicht**, which contains identity, home directory, last connection, pairing
expiry, version comparison, and the last maintenance outcome. **Einstellungen**
contains the alias, default selection, access policies, automatic updates, and sudo
secret assignment; **Aktionen** contains pairing, updates, uninstallation, and
revocation. Settings drafts survive tab changes. Removing a computer is also
available directly in the table and uses the same confirmation. Small screens show
name, status, and actions; operating system and version remain in the dialog.
Adding uses the same settings form and
starts with separate Linux/Windows/macOS (Apple Silicon) icon chips and the selected installation command and
instructions, followed by the optional alias and access settings. Installation
commands are not part of the overview.
Open management dialogs resolve the computer by ID from the shared store. The app event stream refreshes connection status without polling the computer list.

The overview offers **Agents aktualisieren (N)** to the left of **Computer hinzufügen**
when connected, update-capable computers differ from the valid backend installation
target and have no active or recently unconfirmed maintenance. One confirmation names
the selected computers and explains interruption and version synchronization. The UI
then starts each through the existing per-computer maintenance endpoint, rechecking
eligibility before dispatch. The shared manual flow handles individual sudo prompts;
a failed start does not stop the remaining computers. One progress notice follows
the existing maintenance jobs and summarizes confirmed results. Expected interruption
toasts are muted only for the affected computer while its manual update is pending.

An omitted or blank alias is stored as an empty string in the existing column.
`displayName` resolves the custom alias, the last reported computer name, or
`Computer <ID8>` before the first connection. Editing always uses the raw `alias`;
clearing it restores the automatic name. The same name resolution supplies UI
selections, permission labels, protected administrator questions, and model context.

The existing computer-list response includes `backendVersion` and the nullable
`installationTarget`. A missing target disables WebUI updates without preventing
version comparison or other actions. Only matching clean date/SHA versions are
shown as the same source version. Dirty Agent builds are marked locally changed; unknown
or legacy versions cannot be compared. Different UTC dates indicate older or
newer commits, not Git ancestry or the latest published release. Different commits
on the same day remain different source versions. Offline versions are last reported data.
No additional version inventory, schema migration, or remote update probe is used.

## Maintenance admission

Automatic updates use the same maintenance service as manual updates. The global
`GeneralSettings.agent_auto_update_enabled` default is false; the nullable
`ExecutionAgent.auto_update_enabled` overrides it per computer. The computer list
provides the current instance default so the editor can show the effective setting.
Checks run after a connection has been registered, after changing the global default
(inheriting computers only), and after changing a computer's override or sudo secret assignment.
The WebSocket receive loop remains active while the background check dispatches its request.
Backend restarts need no separate scan because Agents reconnect. A busy Agent
can be checked again after another event without consuming an attempt. If the
initial request was definitely not delivered, one automatic retry is eligible
after two minutes. Its deadline and attempt count are stored with the maintenance
job for the target revision. Failed or unconfirmed installs do not restart on
reconnect; a manual update or another target remains possible.

The WebUI uses the app event stream and the common progress notice for automatic
updates. Expected connection errors are muted only for the Agent being updated.
A pending retry is shown as information rather than a failure; the final confirmed
result or unconfirmed outcome is shown separately.

Matching versions, unpaired/revoked computers and unsupported Agents are skipped.
Dirty or unknown backend builds cannot trigger an update. The same running-job lock
and unknown-result window protect both manual and automatic starts.

`sudo_credential_id` optionally references an existing owned personal variable marked
as a secret. The API exposes the reference, never its value. Clearing the assignment,
unpairing or revoking a computer does not delete the personal secret. Deleting the
secret clears the foreign key. Native Linux updates use its current value; an explicit
one-time password takes precedence. Saved passwords are not sent to macOS, Windows or
managed container updates. Elevated model tools use the same reference as a fallback
after explicit and temporary references, through the existing secret-access checks
and independent administrator action permissions. The model never receives the value.

Automatic updates and uninstallation require no active requests, terminals, browser
sessions or setup. Manual updates require confirmation in the WebUI and use
`maintenance.update.interrupt` when advertised. This operation reserves admission,
validates platform prerequisites and sudo authentication through the existing launcher,
then cancels active request tasks and closes terminals, browsers and browser setup.
Atomic file mutations retain their cancellation protection and report their actual
outcome. If draining exceeds 60 seconds the update does not start; protected writes
are not killed. The backend allows 120 seconds for admission, draining and launch.
Older Agents keep the previous busy guard until their first successful update.
Admission is reserved before launching the independent worker; cancellation waits
for the actual launch outcome. Requests
are rejected with `maintenance.busy` while the launcher or installer is active,
including after Agent restart or reconnect. A definite busy rejection restores
the previous backend maintenance record instead of creating a failed update.

Native Linux mutations take a non-blocking exclusive lock on the managed root
directory. The CLI update passes the open lock descriptor to its fetched installer,
while a WebUI worker holds it before acknowledging the private socket handoff.
The Agent probes the same lock; process exit releases it without stale lock files.
Native Windows mutations use a reentrant, cross-session named mutex derived from
the installation path. This serializes CLI and Task Scheduler operations; the
Agent probes that mutex and the queued maintenance request. Managed containers
retain their existing launcher lock, exclusive request file, and activation journal.

## Native maintenance workers

Installed native Linux Agents advertise `maintenance.start`; older installations
need one local installation of a compatible Agent. Requests carry an
action, job ID, and the full Agent target SHA for updates. The existing installer state and `paths()` select every managed
path.

The Linux adapter starts a transient systemd unit as the installation user so the
worker survives stopping its own service. When sudo requires a password, a masked
one-time prompt or the saved update credential supplies it over a private Unix
socket, then to sudo via stdin. The Agent does not store the password or place it
in service arguments or the environment. Sudo rights
must already exist; cached tickets are not shared across services.

The worker uses the existing installer for commit-pinned updates with activation
rollback or for uninstall without purging credentials and workspaces. It reports the
result with the Agent credential and job ID. The backend stores the last job on the
computer; a disconnect is not success, and an unconfirmed result becomes unknown
after the worker's runtime limit. Revoking the computer remains separate. Future OS
adapters implement the same operation with their native service and authorization
mechanisms.

Native Windows installations configure a second, on-demand Scheduled Task during
setup, using the same account and Task Scheduler-managed password as the boot
task. Both run with limited privileges; task ACLs permit that account to manage
its own tasks. Only the fixed installer action runs: the Agent writes an action
and job ID, plus the pinned revision for updates, to its private data directory and starts the maintenance task. That
PowerShell worker reads its DPAPI-protected Agent credential, invokes the existing
installer for update or uninstall without purge, and sends the completion through
the same authenticated backend endpoint. It survives stopping the Agent task.
Missing task setup omits the maintenance capability. Portal maintenance requires
no Windows password request. Native package updates need no system installation of Git or uv.

On Linux, Windows and macOS the native Agent retains its executable identity. Its package includes the browser worker code and locked dependency list, not Playwright, Node or Pillow. Browser setup provisions a private Python environment below `tools/browser-env`. A previously configured browser triggers this preparation during migration. Updates reuse matching environments and check Chromium before activation; rollback can still use the previous environment. Docker and development installations include the browser group up front.

Native Apple Silicon macOS uses the same installer lifecycle below
`~/Library/Application Support/MatoLoop/agent` for new installs, with a user LaunchAgent instead of
systemd. The Agent runs only while that user is logged in. An independent launchd
maintenance job survives stopping the Agent and uses the existing authenticated
completion endpoint. Activation waits for launchd to unregister the old service
before loading the new one; rollback still restores the previous installation.
CLI and WebUI maintenance need no sudo or Homebrew. Separately authorized administrator
operations are independent of maintenance. See the [installation and native acceptance
checklist](../apps/matoloop-agent/README.md#native-macos-installation-apple-silicon).

The Windows installer's `-Home` option is an alias for `-HomeDirectory`; it never
assigns to PowerShell's read-only `$HOME` automatic variable.

## Durable completion delivery

Native Linux, native Windows, and managed Docker workers atomically retain each
completed maintenance outcome under `data/agent-state/maintenance-<job-id>.json`
before attempting the existing authenticated completion endpoint. Records contain
only backend URL, Agent ID, job ID, and terminal status, never credentials or
exception text. They are removed after acknowledgement.

The Agent retries retained outcomes before opening its WebSocket connection, so
completion is attempted before hello can trigger automatic maintenance. While
connected it also retries every 30 seconds, covering outcomes written after startup
and transient HTTP failures without requiring another reconnect. Replay uses the
current credential and checks the stored backend and Agent identity. The existing
endpoint is idempotent for identical completions; its `maintenance.jobUnavailable`
response retires results superseded by a newer job without changing that job.
Unauthenticated or transient failures retain the record. An interrupted worker
without a terminal outcome still becomes unknown; version equality is not proof of
successful maintenance. A removed Agent can replay retained results after reinstall
with its existing identity, but does not run a retry service after uninstallation.

## Integrated computers

Integrated computers require both `integratedComputer` group access and provisioning under **Administration > Computer** (off by default). Personal computers require both `personalComputers` group access and **Eigene Computer erlauben** (`personalComputersAllowed`, on by default). Disabling this setting disconnects personal computers and blocks new connections for everyone, including administrators. It changes neither group permissions nor integrated computer provisioning.

The bundled container runs `matoloop_agent.supervisor`, not the standalone update launcher. Update it through the image. Only the supervisor needs elevated privileges. It assigns a persistent, non-recycled UID/GID per account, creates a private home and drops supplementary groups and privileges before starting each Agent.

On first use the supervisor derives a Linux login from the MatoLoop username (before `@`), using up to 32 lowercase ASCII letters, digits, hyphens and underscores, starting with a letter. Unusable, reserved or taken names fall back to `mato<uid>`. The private `.matoloop-uids.json` ledger binds the UID and login to the account ID, not the current username. Numeric entries retain their original `mato<uid>` login and home.

Back up the entire `/home` mount including `.matoloop-uids.json` with the matching database. Do not share either mount across instances. Separate UIDs protect private files, not login names, loopback services, process visibility or resource usage.

The supervisor updates `heartbeat` in the root-only `/provisioning` directory every ten seconds. The backend atomically publishes `agents.json` for eligible active accounts. Only the backend assigns the integrated flag; a partial unique index allows one integrated Agent per owner. Removing an assignment stops the user's processes without deleting their home.

Only an authenticated owner can request a [factory reset](user/computer-und-terminal.md#integrierten-computer-zurucksetzen). The backend checks the confirmation, current revision, launcher availability and active runs. It revokes the old pairing and clears computer-specific working directories, checkout bindings and session grants, keeping the Agent ID and access policies. A pending reset is durable: the manifest carries `resetRevision`, wake and a fresh pairing token until the replacement pairs. Stopping the service does not cancel an accepted request.

The supervisor drains the old UID, empties the verified home as its owner and removes the account and private group. It records the applied revision with a higher UID/GID before starting the replacement, so retries do not erase the new home. Files outside the home are not removed. If a reset stays pending, check the supervisor logs, ledger, ownership and mounts before restoring service. Never delete the ledger or manually reassign UIDs.

By default, opening a session starts its selected integrated computer in the background. Explicit operations and automations can also wake it after idle shutdown. Concurrent requests share one start. The first start includes a short-lived registration token. Operations require a signed connection and a live capability snapshot, never just the stored operations.

`integratedComputerIdleMinutes` defaults to 30. Zero keeps every assigned worker running. An active backend run temporarily sets the same hold for its computer. The supervisor forwards timeout changes through the worker's stdin. The worker exits only when idle and free of in-flight requests, open resources and other processes under its UID. `AgentActivity` tracks real operations separately from resources that block shutdown or maintenance. Only real operations extend native sleep inhibition; passive status checks do not renew either timer.

## Managed container updates

Standalone production Docker Agents advertise `maintenance.update`, which permits updates
but not native uninstallation. The WebUI shows only supported actions; the backend
and Agent enforce the same restriction. Development containers keep their existing
bind-mounted source and reload workflow and do not advertise managed updates.

The image includes a complete initial installation, started by the container mode
of `scripts/matoloop-agent-installer.py`. Its independent launcher accepts one fixed
update request at a time, prepares a new source checkout and non-editable Python
environment, stamps the source version, and installs the locked `browser` group.
`container-browser-setup.sh` is shared by production builds, development builds,
interactive container browser setup, and updates. It installs the Chromium version
matching that environment's Playwright and retains older browser versions for
activation rollback. Browser execution still uses the unprivileged browser user.

Preparation and a disposable browser probe run before stopping the old Agent.
The launcher activates the prepared environment, checks startup, and restores the
previous environment on failure. An activation journal also restores the previous
release after an interrupted activation. The existing authenticated completion
endpoint records the update result; disconnected Agents are not assumed successful.
Python environments and source releases are rolled back; shared OS packages are
not a transactional snapshot. Docker image recreation restores the base filesystem.

The running backend selects the exact target commit for every WebUI update.
`docker exec <container> matoloop-agent update` obtains that target from the paired
backend before queueing the same update. No Agent branch configuration is required.
Updates live in the container layer: restarting preserves them, recreating the
container restores the selected image. Pairing/configuration under `/data` and the
workspace mount are preserved. Remove the container through the deployment system.
Existing Docker Agents need one image update to acquire the managed launcher.

Backend and Agent versions use the same UTC commit date/SHA helper. Installed
packages contain a build stamp and require no Git to report their version. The
WebUI reports the running Agent version, which can differ from its original image
after a WebUI update. Protocol compatibility remains independent of version equality.

## Native setup

Run `./scripts/install.sh` or `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1`
from a trusted checkout. On Linux and macOS, the instance's `/api/execution-agents/install.sh`
also supports the same selection when saved as `install.sh` or run from a file with `--setup`.
The copied commands use `/install.sh` (Linux and macOS) or `/install.ps1` (Windows) on a trusted
instance. These small scripts download the full setup to a temporary file, pass the instance's
public URL as `--instance-url` or `-InstanceUrl`, and remove the file on exit. The saved URL
wins over `MATO_LOOP_PUBLIC_BASE_URL`, then the trusted request origin. Behind a reverse proxy,
verify the public URL and scheme before distributing the commands.
The shell bootstrap uses `/dev/tty` for the menu because the pipe carries the script.
Setup reads an inherited terminal directly, including after `su`.
None preselects a component. Terminal prompts are in English on all three platforms.
The interactive menu checks the instance version when an installation and server are known.
It compares local revisions without executing discovered applications. A mismatch does not
guarantee that a newer package exists. The preview is advisory: failure leaves offline actions
available, and installation still validates its own target. Explicit `status` stays offline.
The menu offers adoption for unmanaged installations and omits current components from updates. Interactive
installation, adoption and updates require confirmation before staging or downloading packages.
Interactive setup limits implicit choices to Agent over SSH, on Linux ARM64 or without X11/Wayland,
on macOS without a GUI login, and in Windows session 0 or Server Core/Nano Server. Explicit component
flags take precedence. SSH terminals still allow action selection and confirmation.
For unattended setup, specify the action, component and `--yes`. The instance URL must be supplied
or already known. Agent setup uses non-interactive sudo on Linux and requires existing scheduled
tasks on Windows. This does not authorize an automatic fallback to local builds or interactive
pairing. Desktop-initiated updates use the separate restart handshake.
On macOS, setup checks for running apps even without a profile lock. It links the managed bundle
in `~/Applications/MatoLoop.app` and offers to launch it after interactive setup.
The POSIX pipe form without component options and the Windows `/api/execution-agents/install.ps1`
endpoint remain Agent-only. There is no separate setup service.

Run `matoloop-agent` in a new terminal for the interactive menu. `matoloop` remains an alias.
`pair` uses the saved Agent server. Service state and the presence of local credentials are
reported separately; neither is a live connection check. Explicit `run` starts the Agent.
The shared setup adds the user command directory to PATH when missing, using the Windows
user environment or a marked shell profile line for Bash, Zsh and sh. Final removal through
setup removes its own PATH addition. The controller accepts `install`, `adopt`, `update`,
`status`, `source` and `uninstall`, scoped with `--agent`, `--desktop` or `--all`. Use `--instance-url`
to select the target instance. New installations share `${XDG_DATA_HOME:-~/.local/share}/matoloop`,
`~/Library/Application Support/MatoLoop` or `%LOCALAPPDATA%\MatoLoop`. Agent state stays
under `agent`; existing standalone Agents retain their own root and service. Only setup-owned
Desktop installs are managed. Quit Desktop before updates or removal. Each component activates
independently, not as a transaction across both. `--purge` removes managed component data;
existing Electron profiles and Windows Desktop profiles are outside that boundary. Desktop stores
its source, instance and build together in `desktop/install.json` on POSIX or `desktop-install.json`
beside the NSIS-managed directory on Windows. The Agent's independent `agent/install.json` remains
authoritative for headless maintenance. [Desktop updates](../apps/desktop/README.md) reuse the
bundled installer; no additional service or background poller is required.

On Linux and macOS, `.setup-lock` contains the installer's private `<pid>.<nonce>` staging directory.
The next setup reclaims a dead owner's stage, preserving any `previous` backup outside the lock.
An empty or unrecognized lock is not proof of a crash. Before removing an empty legacy lock with
`rmdir`, verify that no setup or staged Desktop update is running. Never delete the shared base.

Use `status` before `adopt`. On POSIX, adoption stages the backend target, checks the existing
Agent registration before replacing its runtime in place, and backs up an external Desktop
as `<original>.before-matoloop`. AppImages require a matching official digest; for renamed
older images specify `--desktop-revision SHA`. The macOS bundle identity and version are
local consistency checks, not publisher authentication. No discovered app is executed.
System packages and explicit checkouts stay separate. Windows adoption retains the runtime
and verifies the installed Desktop against the [exact NSIS payload](windows-agent-acceptance.md#adopt-or-change-sources-without-reinstalling).

`source` reads preferences. `source auto|github|local` changes them offline without launching
an update or restarting either component. Automatic Agent maintenance and Desktop preparation
read the selected source on the next update. Windows Desktop only supports `auto` and `github`.

Use `--from-github` for packages only. With `--build-local`, build the component SHA from
official `develop` or `main` history, never from a branch tip or an instance-provided URL.
Linux and macOS use temporary build directories, the existing Agent builder and Electron packaging.
Git is required, plus Xcode Command Line Tools on macOS, `objdump` for Linux Agent builds,
and Node 22 with Corepack, npm and Node-API headers for Desktop. Windows local builds are
Agent-only; see [native Windows acceptance](windows-agent-acceptance.md).
The separate `--from-source` option uses a local development checkout instead of fetching a release.

## Installation target

`GET /api/execution-agents/installation-target?component=agent` exposes public build metadata:
`revision` (full commit SHA) and `version` (UTC date/SHA version). It requires no
pairing and is not cached. The backend refuses missing, dirty, or inconsistent
build metadata with `maintenance.targetUnavailable`; there is no fallback branch.
Use `component=desktop` or `component=web` for the other targets. The unqualified endpoint retains a complete pair for older installers. Without a component manifest, clean single-revision builds retain their original target. The computer list compares the reported Agent with `installationTarget.version`, not `backendVersion`.

An authenticated app stream requesting `update=web` or `update=desktop` gets an `update-target` hint on each connection without advancing the change cursor. The shared prompt uses a waiting service worker or an independently checked Desktop offer. Browsers without service worker support can reload the changed web build directly. An unchanged target requires no restart.

Standalone Linux, macOS and Windows setup asks for the instance URL if needed, retrieves the
installation target and fetches the matching [native archive](ci-and-releases.md#desktop-test-packages)
and SHA-256 file from the fixed official GitHub repository. The installer checks
the digest and embedded Agent revision before activation. In automatic mode an interactive
POSIX setup can offer a local build only if both package and checksum are absent (404).
Explicit consent persists for later updates. Transport, checksum and validation failures
never select a different source. Unattended updates build only after opt-in. Local CLI
updates query the paired instance (or installation URL before pairing); WebUI jobs
receive the same target directly from the backend. Each operation retains its SHA
through preparation, restart and completion, even if the backend changes meanwhile.
An update may move forward or backward between supported source revisions. Changing
the backend image from a main release to develop or back therefore needs no Agent
branch change. Database downgrade compatibility remains a backend concern.

Package activation uses the existing version directories, service, CLI and rollback
boundary, not a separate updater. Managed native source installs switch to the
verified package on their next update with a package-aware installer. An older
controller may first install the new installer through one last source update.
The switch does not require another pairing or a new workspace.

Explicit POSIX checkouts retain their source mode across updates, even when the
installer prepares a temporary Git snapshot. On Windows, an empty `packageRevision`
marks `-FromSource`; update these installations from the checkout with `-FromSource`.
Legacy Windows snapshots lack that field and are treated as managed. Re-run the
local setup before enabling updates if an old snapshot should stay in source mode.

Agent and backend versions need not match. For one transition release, the backend
accepts v1 only for manual or configured automatic updates (**Update erforderlich**).
Once a computer connects over [v2](../apps/matoloop-agent/README.md#protocol-v2),
the backend rejects v1 for that pairing, even after an Agent rollback.

## Compact source snapshots

Source-based installations and Docker updates retain only the
Agent package sources, package metadata and lockfile, shared version package,
required lifecycle scripts, and license. Backend, frontend, tests, and Git metadata
are not part of the installed snapshot. The full checkout is temporary preparation
input; its version is stamped before packaging and before that checkout is removed.
Reinstalling a native Linux snapshot reuses its validated stamp without requiring
Git metadata. Existing installations adopt the compact layout through their normal
update, preserving their identity and workspace. The production Docker image
already uses an explicit source selection. Source download size is unchanged.
The first update can still use an older installed controller's full-source
preparation; subsequent updates use the new compact selection.

# MatoLoop Agent

Agent commands run in fresh processes with explicit directories and environments.
The Control Center displays their live output and saved results separately from
the personal interactive terminal. Shell inspection classifies commands without a
recognized write as `shell.read`, even when analysis is incomplete; this is not a
sandbox guarantee.

Windows shell commands inherit only an allowlisted environment, including
`ProgramFiles` and `ProgramFiles(x86)` for tools such as NuGet. Other host variables,
including Agent credentials, are not inherited automatically.

On Windows, shell completion follows the shell process exit, not the lifetime of
detached children. Output is drained for up to one second after exit; channels
still held open are closed and reported as truncated. Detached children are not
managed background jobs, and a successful launch does not prove service readiness.
Redirect detached service output to files and check readiness separately.

Standalone agent with a portable connection and dispatch core. Linux provides bounded filesystem, process, POSIX terminal, transfer, OpenSCAD, browser, credential-storage, and session-cache operations. Native macOS on Apple Silicon provides POSIX files, Bash shell, PTYs, search, transfer, optional browser, and cache operations. The Windows adapter advertises its native filesystem, PowerShell, search, transfer, browser, and cache operations. It connects outbound to the MatoLoop backend and has no backend package or database dependency.

Linux and macOS Agents running as a regular user advertise `administrator.run` when system `sudo` is available. Only individually authorized operations run in a short-lived worker. An anonymous Unix socket pair carries the request and response independently of sudo's password input, even with cached authentication.

POSIX moves use atomic no-replace rename after path and size checks. Cross-device moves and moves requiring destination ownership changes use the copy path. Copies recreate symbolic links without following them and retain owner execute permission on private files, not set-ID bits. Copies are not full metadata backups.

Platform adapters compose host operations behind the common core. Linux and macOS use normalized absolute POSIX paths; Windows uses forward-slash drive-letter paths such as `C:/Users/Ada/workspace` on the wire. Native Windows paths are converted at the Windows adapter boundary. macOS reports `platform: darwin`; the protocol, database, and existing Computer UI are shared. Unsupported capabilities are not advertised.

The [browser runtime](BROWSER.md) provides disposable per-chat Chromium profiles,
isolated per-chat headless automation and graphical viewing on native/container agents, explicit prerequisite setup, and bounded browser actions.

## Computer-bound MCP over stdio

Configured stdio MCP servers run with the Agent account's operating-system access,
not in a sandbox or under a RAM quota. Saving a connection does not launch it;
catalog refresh uses a separate short-lived discovery process. Authorized tool
calls lazily start or reuse one process per chat and connection on the selected
computer. With a current backend, the process does not expire in idle time. A
concurrent call to the same process returns `mcp.busy` without running. Call
deadlines still apply. At most four MCP processes run at once, including
discovery. Users can close idle processes under **Aktive Sitzungen**.
Process state is volatile: explicitly save or export important work rather than
assuming autosave. See [computer-bound stdio](../../docs/integrations.md#computer-bound-stdio)
for configuration and lifecycle details.

## Configuration

```json
{
  "homeDirectory": "/home/mato/workspace",
  "shellExecutable": "/bin/sh"
}
```

`homeDirectory` is mandatory and canonicalized at startup. The configuration file's parent directory is the agent data directory for credentials, transfers, and cache data. New native Linux installations read `${XDG_DATA_HOME:-~/.local/share}/matoloop/agent/data/config.json` by default; macOS uses `~/Library/Application Support/MatoLoop/agent/data/config.json`. Existing installations keep their previous paths. `MATOLOOP_AGENT_CONFIG` or `--config` selects another file, including `/data/config.json`.

Personal terminal.open and terminal.run require POSIX PTYs and a configured
`shellExecutable`. Unsupported operations are omitted from the advertisement.

Run `matoloop-agent pair` to enter the backend WebSocket URL, agent ID, and one-time pairing token. Non-interactive pairing uses `MATOLOOP_AGENT_BACKEND_URL`, `MATOLOOP_AGENT_ID`, and `MATOLOOP_AGENT_PAIRING_TOKEN`. `ws://` requires `allowInsecure: true`.

Run locally:

```bash
uv sync
uv run matoloop-agent --config config.example.json pair
uv run matoloop-agent --config config.example.json run
uv run matoloop-agent --config config.example.json cache-clear
```

Stop the Agent before running `cache-clear`. The Agent reuses verified, read-only skill
versions under its existing cache limit; active runs pin those versions until release or
disconnect. The Agent rechecks the files against their revision before each reuse and
rebuilds changed versions once they are no longer in use. Copy resources elsewhere for
edits or generated output. Approved shell commands are not sandboxed and can change files
after validation if the local account has sufficient access.

After shared native setup, open a new terminal and run `matoloop-agent` for the menu,
`matoloop-agent status` for local service and pairing details or `matoloop-agent pair`
to retry pairing. See [native setup](../../docs/computer-maintenance.md#native-setup)
for PATH management, the `matoloop` alias and component selection.

## Native Linux installation

From a MatoLoop checkout, run the [shared installer](../../docs/computer-maintenance.md#native-setup) as a normal user:

```bash
./scripts/install.sh install --agent
```

Or copy the setup command from **Einstellungen > Computer** on a trusted instance:

```bash
curl -fsSL https://mato.example/install.sh | sh
```

Standalone setup uses a native archive under `~/.local/share/matoloop/agent`,
without a separate Git, Python or uv installation. It offers to install only missing
Debian/Ubuntu system packages. Chromium and browser
host dependencies are installed later through the browser integration. The setup asks for the Agent home directory
and normal MatoLoop instance URL, derives the WebSocket endpoint, and reuses the Agent's secure
pairing prompt. An `http://` instance enables insecure transport; use `https://` outside a trusted
local network.

The systemd system service starts at boot and runs with the installing user's permissions. The
installer uses `sudo` only to manage that service and optional system packages. Use `--from-source`
in a checkout to deploy local development changes. The same script is
installed as the `matoloop-agent` command; there is no second wrapper implementation:

```bash
matoloop-agent update
matoloop-agent install
matoloop-agent status
matoloop-agent uninstall
matoloop-agent uninstall --purge
```

Standalone setup and `update` retrieve the pinned Agent commit SHA from the running
backend's `/api/execution-agents/installation-target?component=agent`. Packaged installations stage a new release
after verifying the archive checksum and revision. See [installation target](../../docs/computer-maintenance.md#installation-target).
Updates can move forward or backward; they do not change a user's original checkout.
There is no branch prompt. Use `install` from a checkout to deploy local development changes.
Dirty or unknown backend builds cannot supply a reproducible managed installation target.
`uninstall` preserves credentials, while `uninstall --purge` removes all managed Agent files. Both
offer to remove only the system packages recorded as newly installed by MatoLoop. Agent
home directories and workspaces are always preserved. The first platform implementation targets
Linux system services with systemd. Browser and personal terminal capabilities remain unavailable
when their host prerequisites are declined or unsupported.

### Build or test a native package

Run the setup script in a Git checkout with uv on the native target. `--build` uses
the frozen project dependencies and PyInstaller, writing the archive and adjacent
SHA-256 file to `dist/` or `--output-dir DIR`. `--from-package ARCHIVE --verify-only`
checks and smoke-tests a trusted local archive without activating a service. Remove
`--verify-only` to install it. `--from-source` uses local changes directly, without
a CI build. Windows PowerShell equivalents are `-Build`, `-OutputDir`, `-FromPackage`,
`-VerifyOnly` and `-FromSource`. Never use an untrusted installer or local archive:
checksums protect against corruption, not a compromised publisher.

The native package does not include Playwright, Node or Pillow. Use the existing
[browser setup](BROWSER.md#setup-and-verification) to install the optional worker
environment and Chromium. Docker images and the default development sync include
the browser dependencies; production source builds opt in with `--group browser`.

## Native macOS installation (Apple Silicon)

In **Einstellungen > Computer**, select **macOS (Apple Silicon)** and run the displayed
command in Terminal as the user who will own the Agent. The existing `install.sh`
endpoint selects the OS automatically. Intel Macs and Rosetta are not supported.
No Homebrew, root account, or sudo is required. The installer keeps the background
bundle `MatoLoop Agent.app` under `~/Library/Application Support/MatoLoop/agent`.
Use `~/.local/bin/matoloop-agent` if that directory is not on
your `PATH`. Pair with the Computer ID and one-time token from the UI.

The user LaunchAgent at `~/Library/LaunchAgents/com.matoloop.agent.plist` starts at
login, not before login, and stops at logout. There is no tray app or system daemon.
The existing CLI provides `pair`, `install`, `update`, `status`, `uninstall`, and
`uninstall --purge`. CLI and WebUI updates use the running backend's exact commit,
not a branch or Homebrew package. Uninstall preserves credentials unless purged;
workspaces are never removed.

The configured shell is `/bin/bash`, using the existing shell inspector. POSIX files
and interactive PTYs are available. The installer supplies pinned, checksum-verified
arm64 ripgrep privately at `tools/bin/rg` for file search; no Homebrew setup is needed.
OpenSCAD is not advertised. Installation and maintenance do not require sudo.

macOS privacy controls (TCC) still govern Desktop, Documents, Downloads, and other
protected folders. A shell or MatoLoop approval does not grant OS access. If access
is denied, use an accessible workspace or review the relevant permissions in macOS
System Settings; do not bypass TCC. A LaunchAgent may have a different access context
from Terminal.

Browser support is optional. Use **Browser einrichten** in the existing Browser
integration to install pinned packages and matching Chromium privately without
administrator rights or interactive input. Setup output is read-only and replayable,
as on Windows; opening a browser never installs it automatically.

### Native macOS acceptance

Linux/container checks do not verify launchd, TCC, or native Chromium on Apple Silicon.
Before declaring native acceptance, check on an arm64 Mac: fresh install and pairing,
login/logout autostart, CLI status and backend-pinned update/rollback, WebUI maintenance,
POSIX file mutations/search, app bundle moves, approved sudo operations with and without
cached authentication, Bash and PTY interaction, protected-folder denial, optional
Browser setup/replay and sandboxed readiness, automation/viewer/file staging and chat
isolation, and uninstall with workspace preservation. Native acceptance is not implied
by the implementation or by passing Linux suites.

## Native Windows installation

Open **Windows PowerShell as a regular user under the account that should own the Agent**.
Copy the Windows installation command from **Einstellungen > Computer** and approve
UAC for task registration with that same account, not another administrator account.
The script installs a standalone release under `%LOCALAPPDATA%\MatoLoop\agent` and creates
`%USERPROFILE%\mato-loop-agent\workspace` as the default Agent home. A startup
Scheduled Task runs under the installing account, using a password supplied only
to Windows Task Scheduler at installation. Use `-FromSource` in the repository for development.
Shared setup adds `%LOCALAPPDATA%\MatoLoop\bin` to the user PATH if missing.
Windows PowerShell is the shell for `shell_run`.

Interactive setup starts pairing with the backend URL supplied; enter the computer
ID and token from the UI. Use `matoloop-agent` from CMD or PowerShell for `pair`, `update`,
`status`, `uninstall`, or `uninstall --agent --purge`. CLI setup finishes before stopping an
existing Agent; a failed version switch may keep the compatible launcher. Pairing
failure leaves the installed Agent intact.

**Existing Windows installations need one rerun of the downloaded installation
command to acquire the CLI launcher.** Do not uninstall or purge first; pairing and
the workspace are preserved.

The setup also registers an on-demand maintenance task. **Agent aktualisieren**
in the Computer settings uses that task and the same installer update function;
both tasks run under the installing account without elevation. Task Scheduler
stores the account password, while the Agent's own pairing state uses DPAPI.
Setup and updates follow the running backend's exact commit, including backward transitions. Deinstallation
removes the private tools, including MinGit, and never removes the workspace.
Browser support is optional: use **Browser einrichten** in the browser integration
to install Playwright, Pillow, and matching Chromium in the private Agent directories.
Setup is non-interactive and needs no administrator privileges. Updates retain the
browser packages and probe matching Chromium before activation.
OpenSCAD and interactive terminals are not advertised by the Windows adapter.

## Idle sleep during local work

The native Agent prevents automatic idle sleep while handling local operations, including browser
setup, and for five minutes after the last one finishes. Idle connections and background polling
do not extend that period. Commands typed into the personal terminal are not tracked through
completion. Stopping the Agent releases the assertion without the grace period, as does a backend
disconnect unless browser setup is still running locally. The Agent does not keep the display on
or prevent screen locking.
Do not rely on it to prevent sleep when closing the lid or explicitly putting the computer to sleep.

macOS and Windows use native power management APIs. On Linux the Agent uses logind and falls back
to an idle-only lock if the combined idle and sleep lock is denied. Support depends on the desktop
and its power policy. Container Agents do not inhibit host sleep. If the OS does not grant an
assertion, local work proceeds normally.

To verify on macOS, run a shell command longer than the configured idle sleep time. Check
`pmset -g assertions` for `MatoLoop Agent work` while it runs, and confirm that the assertion
disappears five minutes after the work finishes or immediately when the Agent disconnects.

## Container updates and development checks

The bundled supervisor provisions [integrated computers](../../docs/computer-maintenance.md#integrated-computers) automatically and updates only through the image. Standalone Docker Agents can update to the running backend's Agent target through **Agent aktualisieren** or `matoloop-agent update`. Updates survive restart; recreation restores the selected image version. Data and workspaces remain in their mounts. See [computer maintenance](../../docs/computer-maintenance.md) for lifecycle and recovery details and [Windows acceptance](../../docs/windows-agent-acceptance.md) for native validation.

Run repository checks from the root through the development stack:

```bash
./scripts/dev.sh check matoloop-agent
./scripts/dev.sh test matoloop-agent
```

## Protocol v2

The Agent accepts only v2. Each authenticated WebSocket connection starts with
`hello` (`protocolVersion: 2`), advertising `agentId`, `agentVersion`, `computerName`,
`platform`, canonical `homeDirectory`, operations and a fresh 32-byte Agent nonce.
The Agent verifies the backend's Ed25519 signature on each `welcome`, `request`
and `cancel` before acting. Each signature covers the Agent UUID, nonce, implicit
per-connection sequence number (starting at 0 for `welcome`) and exact JSON bytes.

The backend keeps its private key at `/data/secrets/signing.key`. The Agent
pins the public key from the `X-MatoLoop-Signing-Key` pairing response header.
With an unpinned legacy credential, it pins the key once on the first valid signed
v2 `welcome`. Use a trusted path for pairing and the entire
[upgrade](../../docs/user/aktualisierung.md#agent-protokoll-auf-v2-umstellen).
Signatures cannot protect against a compromised first contact or backend. TLS
remains essential for confidentiality, Agent `response` and `event` messages,
and update downloads.

Linux filesystem operations use normalized absolute POSIX paths and traverse from an open `/` descriptor with `O_NOFOLLOW` on every component. Windows uses normalized forward-slash drive paths and rejects reparse-point traversal. Copy and move use absolute source and destination paths. Process and shell working directories are absolute. `shell.inspect` returns absolute targets and an inspection revision without root metadata.

The fixed terminal operations are `terminal.open`, `terminal.read`, `terminal.write`, `terminal.resize`, `terminal.close`, and `terminal.run`. Interactive shells and one-shot terminal runs execute with the agent operating-system user's rights. PTYs are live process state and are not persistent terminal sessions.

File size, transfer size, response size, entry count, timeout, cache, and atomic mutation protections remain enforced. The agent is not an operating-system sandbox; deploy it under an appropriate container, VM, operating-system user, and network policy.

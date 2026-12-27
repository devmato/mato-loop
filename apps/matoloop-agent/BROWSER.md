# Browser Runtime

Native Linux, native Windows, Apple Silicon macOS, and Linux container Agents expose the same
`integration.browser.*` operations. Chromium
runs headless by default with its renderer sandbox enabled and selects its own graphics backend. See [native desktop views](../../docs/browser.md#native-desktop-views) for the optional Electron transport, temporary website storage and download limits. The default runtime uses no X11 desktop, VNC process or
public debugging listener. The backend owns authorization and chat bindings; the Agent
owns browser processes, website traffic, local profiles and page input.
On Linux, the user agent uses the installed Chromium major version with the regular `Chrome`
token, avoiding blanket `HeadlessChrome` blocks. Headless mode, automation signals
and the renderer sandbox remain unchanged; this does not guarantee website access.

## Runtime and Storage

`BrowserManager` routes opaque browser IDs to `BrowserRuntime` instances. Each runtime
reuses the existing worker subprocess, typed private JSON pipes, execution lock, file
staging and shutdown path. Each chat on an Agent reopens its own native Chromium profile,
including persistent cookies and site storage, after browser close or Agent restart.
Chromium recovers data already written to disk after a crash; recent unflushed writes may
be lost. Sites that use session-only cookies may require a new login when Chromium restarts;
the Agent does not override Chromium's session-cookie behavior. The Agent does not export
cookies or site storage to the backend or synchronize them between computers. Eight workers
can run per Agent, at most one per chat.

The protected backend/Agent/owner namespace remains under `<data>/tools/browser`.
Root Linux Agents launch workers as `matoloop-browser` without supplementary groups;
non-root Linux, macOS, and Windows Agents use their own account. Windows profiles and staging
stay beneath that namespace, inheriting the managed installation's account-restricted
ACL. Storage traversal refuses reparse points through the existing Windows file handles;
Linux and macOS also verify numeric ownership. Worker environments are allowlisted and
contain no Agent credentials. New profiles use `browser/profile-v1-<session UUID>`; legacy
`browser/profile` and old temporary profiles are not reopened, migrated, or deleted by the
profile operation. Private storage may contain sensitive website data. There is no
Agent-level encryption, profile size quota, or automatic profile expiry; use a single
Agent process per data directory.

The backend can send `integration.browser.profile` with `{ownerId, sessionId, action}`
(UUIDs and `status` or `delete`). `status` returns `{exists: true}` when there is an active
runtime, a stored profile, or a tab checkpoint, without creating storage. `delete` stops
the chat's runtime before removing its profile and tab checkpoint and returns `{exists: false}`
on success, including when there is nothing to remove. Start and delete are serialized per
chat. Deletion is local, not a secure erase, and does not revoke remote website sessions
or delete files already transferred to backend storage.

Tab recovery uses a separate, best-effort checkpoint of restorable URLs and the selected
tab. It has no automatic expiry while the chat has a v1 profile. Legacy-only checkpoints
and interrupted writes still expire after seven days. A close with `preserveTabs: true`
keeps the checkpoint; the legacy close default discards it without deleting the Chromium
profile.

Worker shutdown has a 10-second cleanup budget, runtime termination 12 seconds, and
Agent shutdown retains its existing overall deadline. Browser workers close concurrently.
Windows browser workers and setup processes own non-inheritable, kill-on-close Job Objects
before starting children; process exit also terminates surviving descendants.
Setup probes use disposable profiles. Viewer transports, the HTTP disk cache, and staged
files and downloads stay in temporary runtime storage, removed on orderly close; abrupt
host failure cannot guarantee cleanup. Completed downloads stream to backend session files
with SHA-256 verification; worker staging is deleted only after successful backend storage. Existing
computer downloads are not moved or removed. Transfers support 1 GiB per file and 2 GiB
aggregate staging, while observations retain their separate 64 MiB limit.
Linux and macOS additionally cap in-progress download files through `RLIMIT_FSIZE`; Windows
checks completed downloads before retaining them but has no corresponding hard
in-progress file-size limit. Allow disk headroom for unfinished downloads on Windows.

## Viewer Protocol

`integration.browser.view` opens the existing outbound authenticated binary relay from
the runtime's private Unix `view` socket on Linux. Windows and macOS use an ephemeral
`127.0.0.1` listener authenticated with a per-worker 256-bit secret passed only through
the private worker pipe. Authentication must finish within five seconds before any
frames or input are accepted. This is the typed viewer stream, not a CDP endpoint.
The backend supplies an opaque relay ID and
one-use token, never an arbitrary URL or port. Closing a viewer does not close Chromium.

Both directions use a four-byte big-endian payload length followed by UTF-8 JSON:

- Worker output: at most 4 MiB; `type=frame` contains the CDP JPEG as base64, or `type=state`
  publishes metadata only. Metadata includes the viewed `tabId`, shared `activeTabId`,
  `preview`, `inputEpoch`, manual-control state, viewport size and an optional website dialog.
  Tab metadata (`tabs`) is sent on attach and when the list changes.
- Viewer input: at most 32 KiB, validated as `BrowserInput`. Supported kinds are mouse,
  key, text, release and dialog. No raw CDP request is accepted. Coordinate, key, text,
  numeric and UTF-8 limits apply before dispatch. A separate `watch` message requests a
  read-only view of an existing `tabId` (`null` follows the shared active tab again).

Each viewer retains only the latest pending screencast frame. Acknowledgments follow bounded
socket writes independently for each viewer; a slow viewer does not block others. Images are drawn
only if their tab/epoch still matches; input is enabled only after a matching image has
been drawn. Viewer frames are never persisted or inserted into model context.

The WebUI reuses a bounded receive buffer across packets. It coalesces hover positions and
accumulates scroll deltas per animation frame, flushing before clicks, drags and key events.
Control changes discard pending movement rather than replaying it on another tab or input epoch.

The worker checks membership of the live viewers, selected tab, input epoch and manual
flag under the input lock. Each model action disables input, releases held keys/buttons
and rotates the epoch before acknowledgment. Returning to manual control rotates the epoch
without restarting the screencast for the same page. Multiple viewers may subscribe;
joining or leaving does not close another stream. Changing input sources releases held input.
Backend runtime-ID and snapshot guards protect model operations and post-approval execution.

## Controls and Tools

Host navigation retains typed state/new/select/close/navigate/back/forward/reload/stop
operations. Native chrome controls are removed. Navigation acknowledgment means accepted,
not page-load completion; bounded CDP history/loading observations keep Stop usable.
Resize changes all runtime page viewports without restarting Chromium. Website popups
become tabs within the same runtime. Website alerts/confirmations/prompts are rendered
by the WebUI during manual control.

Clipboard endpoints never access the host clipboard. Writing inserts bounded literal
text in the focused page. Reading/copying returns the focused frame's selection, excluding
password inputs. The frontend owns explicit local clipboard access. Copy uses the Clipboard
API or Quasar's HTTP-compatible fallback without a dialog; paste retains its text dialog.
This is text selection/insertion, not native copy/paste menu or custom copy-handler emulation.

Model tools retain the existing execute envelope, AI accessibility snapshots and ref
resolver. Reading includes navigation, new/select tabs and scrolling. Interaction is write.
Website JavaScript requires browser use; Python additionally requires a distinct code grant resource. Free Python retains
worker-account OS authority; this is not a language sandbox or protection against code
reaching other runtime data. No browser-specific permission engine is introduced.

Existing file transfer, managed download origin, observation guards, snapshot-file
staging, screenshot scaling, code-result and diagnostic bounds remain unchanged. Actual
approval waits capture a guard and revalidate before effects; automatic operations do
not take whole-page approval snapshots. Unknown effects are not automatically replayed.

## Setup and Verification

Both images and managed container updates call `container-browser-setup.sh` for the
pinned Playwright Chromium and host libraries. Native installation remains explicit;
Linux host package installation requires interactive consent. Readiness performs a real
sandboxed headless launch and screenshot. Missing sandbox support fails closed.

The native archive contains the worker source and a locked install recipe, not Playwright,
Node, Pillow or Chromium. Browser setup downloads the target's uv wheel from PyPI, checks
its SHA-256 against the packaged lock data and uses it to install private managed CPython
and hash-checked binary wheels under `tools/browser-env`. No global Python or uv is used.
The same worker handles headless Chromium and Desktop CDP connections.

When `tools/browser` already exists, native updates run `browser-install` before activation.
The first migration or a dependency change needs network access. Unchanged environments
and matching Chromium are reusable offline. Dependency sets coexist and Chromium cleanup
is disabled during setup so a failed update can return to the previous runtime.

Windows and macOS setup run non-interactively under the Agent account without elevation.
Setup output uses the bounded replay API; there is no interactive setup terminal.
macOS workers run as the installing user; TCC protected-folder restrictions still apply.
Setup inherits only explicit proxy, certificate and Playwright download-host settings
from the Agent environment; browser workers do not inherit those installation settings.
Windows source updates include the browser dependency group when installed. Targets
predating Windows browser support remain installable without advertising browser operations.

Run checks with `./scripts/dev.sh`. The Agent suite verifies real independent browser
profiles, page streaming, Unicode input and server-side input fencing in the development
container. Backend tests retain owner/origin/runtime/file-policy and transport checks;
frontend tests cover framing, stale images, input gating and Quasar website dialogs.
The Windows CI job runs `test_windows_browser.py` with native sandboxed Chromium,
including worker pipes, authenticated streaming, Python/JavaScript automation, file
staging and profile isolation. Scheduled Task acceptance remains a separate native check.
Native macOS acceptance also requires an Apple Silicon host; Linux suites do not verify
launchd, TCC, or the native browser. See [the macOS acceptance checklist](README.md#native-macos-acceptance).

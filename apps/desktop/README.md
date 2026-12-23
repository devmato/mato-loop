# MatoLoop Desktop

This Electron client loads the existing Quasar PWA at an explicit HTTPS origin. It packages only a connection form, native code and the standalone Agent installers. See [test packages](../../docs/ci-and-releases.md#desktop-test-packages) for builds, update limits and checks. The installer uses the [running instance's revision](../../docs/computer-maintenance.md#installation-target); the managed Agent service does not depend on the desktop process.

The connection screen has a local preload, not a network-exposed configuration API. Remote pages run sandboxed without Node. The main process checks the window, top frame and origin for each bridge call. A new server uses a separate persistent Electron session; switching servers does not log the previous account out. Only native UI can confirm installation. Never point the app at an untrusted server.

The existing authenticated events stream can opt into live `desktop-push` events for the current owner. They use the existing server-side inactivity and unread checks. No banner is replayed after reconnect. The PWA maps opaque click IDs to known navigation targets; Electron never opens a notification-supplied URL. Separate Web Push subscriptions in other clients remain independent.

On macOS the native window controls share the drawer or top session row. The main window inserts `mac-titlebar.css` on each document load, including PWA updates. Keep the drawer toolbar, navigation toggle and tab selectors aligned with the web client. Only the free space is draggable; tabs retain their reorder behavior.

For browser rendering and its trust boundary see [native desktop views](../../docs/browser.md#native-desktop-views). The Linux Electron test in `tests/native.cjs` uses the real Python worker, not a second implementation of its tools. It requires a disposable home and display. The default Node tests run through `./scripts/dev.sh test desktop`.

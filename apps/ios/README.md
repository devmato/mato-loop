# MatoLoop for iPhone and iPad

Install a development build on a registered device, without TestFlight or an App Store submission. The iOS/iPadOS 17+ app bundles the same Vue/Quasar frontend as the web app, using Capacitor 8.5.0 through Swift Package Manager and `@capacitor/core`. CarPlay requires an iPhone with iOS 26.4 or newer. The device settings, speech, notifications and Share extension are native. No remote `server.url` or separate mobile UI is required.

## Bundle the frontend

From the repository root, build the local SPA before opening Xcode and after frontend updates:

```sh
./scripts/dev.sh compose run --rm --no-deps -T frontend sh -lc 'yarn install --immutable && yarn ios:build'
```

The build copies generated assets to `apps/ios/MatoLoop/public/` (ignored by Git). If building on a different computer, transfer that directory with the Xcode project. Do not copy signing overrides or keys. Keep the Swift package version aligned with the JS package. This existing Xcode project embeds Capacitor directly; do not generate a second iOS project with `cap add`.

Local assets load at `capacitor://localhost`. The app forwards relative `/api/` requests to the configured HTTPS origin. Native streams handle authenticated SSE and WebSockets. The normal session stays in the device-only, unlocked Keychain. External login uses an isolated browser, never the privileged app bridge. Web and PWA clients continue using their existing origin. Keep the frontend and backend on compatible revisions; deploying server changes does not update the bundled JS.

## Install from Xcode

1. Deploy a MatoLoop server build that includes `/api/health/ios-client` and the native push migration. Use its HTTPS origin (no path), with an iPhone-trusted certificate. The server can be on your LAN or VPN; public internet access is not required.
2. On a Mac with an iOS 26.4+ SDK, open `apps/ios/MatoLoop.xcodeproj`. Register the iPhone, enable Developer Mode when prompted and use the same team and App Group for `MatoLoop`, `MatoLoopShare` and `MatoLoopNotification`. Register both extension IDs (app ID plus `.share` and `.notification`) with App Groups. The extensions can use automatic signing.
3. Enable Push Notifications, App Groups and **CarPlay Voice-Based Conversation** on the main App ID. Generate a development profile for that ID, certificate and phone. Select it **manually** on the app target; the extension can use automatic signing. Set `DEVELOPMENT_TEAM`, `MATOLOOP_PROFILE` (profile name) and, if needed, `MATOLOOP_BUNDLE_ID` and `MATOLOOP_APP_GROUP` in the untracked `Signing.local.xcconfig` next to `Signing.xcconfig`. Run scheme `MatoLoop` on the iPhone. The Apple Push topic must match the final app ID, not the extension ID.
4. Enter your server address and sign in. The menu entry **Serververbindung** can change the origin independently of the web UI. A successful switch starts a new login with an isolated WebKit data store; native requests never reuse the old server's cookie. Setup and recovery remain available without working Wi-Fi.

## Interactive notifications

Enabling push automatically registers a device-generated key over authenticated HTTPS. The server stores it inside the encrypted subscription. Only the preview key and subscription binding use the App Group Keychain after first unlock. The login remains in the main app's unlocked Keychain. APNs receives a neutral alert, subscription ID, optional badge and a per-subscription opaque thread ID. Text, target, reconciliation IDs and action tickets travel inside the AES-256-GCM envelope. The service extension authenticates the subscription as associated data before adding text and actions. Missing keys or extension timeouts leave a neutral alert. Upgrade the app and server together: older clients cannot route or act on encrypted targets and older servers can send plain routing IDs.

Actions use the normal HTTPS login. The server verifies a 15-minute MAC over the device, key, source IDs, category and revision and checks live ownership before dispatching to the regular handlers. A compact approval uses the existing chat details and offers the original requested scope in a native confirmation. When the scope cannot be displayed completely or another scope is needed, open the exact request in the chat. A batch never offers approval or reply. After committed reads or decisions, a coalesced background push requests reconciliation without exposing content. Delivery is best effort and needs an accessible login and server. The app also reconciles on activation and after local reads or decisions.

## Verify on a phone

- Sign in and opt in under **Einstellungen > CarPlay**. Test a cold launch in CarPlay Simulator and a parked car after locking the phone. Start a personal chat, ask a follow-up, stop, disconnect and interrupt with a call. Verify that only the voice template records and no answer text is displayed. The scoped grant is device-only after first unlock, tied to the login and personal chat, valid for at most seven days. It does not grant approval or arbitrary session access. Verify logout and instance changes invalidate it. Offline opt-out clears local access, but server revocation is best effort.
- Cold launch with and without a connection; validate invalid URLs, wrong server, HTTPS trust, sign-in, logout, and switch to a second instance. Verify that stale push taps and saved session shortcuts cannot open a session on the new instance.
- Set up Apple Push as described in the handbook, then enable it from **Control Center > Benachrichtigungen**. Send a test from **Administration > Benachrichtigungen**, then check real responses from two sessions in the same batch window. Tapping each notification must open its own signed-in destination. Test disable/re-enable and App Store-independent development signing with APNs Sandbox.
- Check automatic previews with iOS previews hidden and after unlocking. Long press to reply to a finished chat, answer a single question, and review and confirm a run or session approval for a short shell command. Check that the full request opens when details do not fit and that the first Watch action never grants access. Resolve a request on another device first; the old action must fail, and the next sync must remove it. Verify the badge after marking a batch read, neutral fallback without a matching key and no automatic resend after losing VPN access.
- Check the [assistant and Share scenarios](MatoLoop/Assistant/README.md#verify-on-an-apple-device). Assign **Sprachgespräch starten** to the Action Button on a supported iPhone through system settings.
- Allow microphone access for a chat recording. Record again after relaunch: the bundled main page should use the iOS permission without a second WebKit prompt. Revoke access in Settings and verify recording is denied. Embedded previews must never receive microphone access.
- On iPhone and iPad, download a chat file and an image. Select a destination in Files and verify the exported names and contents; cancel a second export and verify that nothing is saved. Try downloading with the server unreachable and check for a visible error. Use the image context menu to save to Photos and verify that the app adds the image without requesting read access or quitting.
- Check chat and reconnect, upload, notifications, automations, admin, interactive terminal, remote browser and sign-in callbacks. Check light and dark mode, the keyboard and iPad rotation/window sizing. Web/PWA tests do not validate this device coverage.
- On an iPhone with a Dynamic Island or notch, check portrait and both landscape orientations. Only the background should extend past the safe edges. Verify tabs, drawer controls and full-screen dialogs remain tappable, the composer meets the keyboard without an extra bottom inset, and dismissal restores the full safe height. Switch themes and check the surrounding color.
- On iPad with a hardware keyboard, focus the chat composer in a resizable window: the shortcut bar should not shrink the web view. Switch to the docked onscreen keyboard: the composer should remain visible. Dismiss it and check that the web view fills the window again.

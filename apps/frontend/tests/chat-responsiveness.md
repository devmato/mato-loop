# Chat responsiveness acceptance

The regular frontend suite includes `chat-responsiveness.spec.js`. It uses real Pinia actions with mocked HTTP and EventSource, a ten-tab workspace with three running summaries, and an 80-message tail of each simulated long chat. It checks cold versus warm navigation, draft isolation, and snapshot recovery without accepting stale deltas. It does **not** make latency assertions or exercise the browser, database, network, or concurrent backend runs.

```sh
./scripts/dev.sh test frontend
./scripts/dev.sh check frontend
```

## Set up the isolated browser workload

1. Coordinate with the stack owner. From the intended worktree, use `./scripts/dev.sh status` to verify its checkout and Web UI URL. Use only a **disposable test account** on that instance. Configure an approved text model that supports tools and can stream at least three simultaneous requests. Use one foreground Chromium window on the intended client hardware, at desktop width (e.g. 1440 × 900), 100% zoom, no CPU/network throttling. Close the Control Center. Record the worktree revision, serving mode (e.g. Quasar dev, not production), browser, host, viewport, model, and concurrency.
2. In the authenticated test app's console, read only the test account identifier: `await fetch('/api/auth/me').then(r => r.json()).then(data => data.userId)`. Seed that account using the existing Compose workflow; this writes 10 chats × 400 persisted, alternating user/assistant messages with unique markers, lists and fenced JSON. Save the returned fixture JSON locally. It includes a message-200 deep link for each session.

   ```sh
   ./scripts/dev.sh compose exec -T backend uv run --no-sync python -B \
     /workspace/apps/frontend/tests/chat-responsiveness-seed.py --owner-id TEST_ACCOUNT_UUID
   ```

3. Initialize the disposable account's preferences and kept tabs using the existing browser API below. Replace `{}` with the JSON printed by the seeder. This replaces the account's workspace tabs. Open `/?session=<RP04 id>` and verify `RP01`–`RP10` are all visible. These are MatoLoop session tabs, not ten browser pages.

   ```js
   const fixtures = {}; // Replace {} with the seed JSON.
   const request = async (path, method, body) => {
     const response = await fetch(`/api${path}`, {
       method, headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
       body: body === undefined ? undefined : JSON.stringify(body)
     });
     if (!response.ok) throw new Error(`${method} ${path}: ${response.status}`);
     return response.json();
   };
   await request('/users/me/preferences', 'PUT', {
     sessionTabsEnabled: true, sessionTabsLimit: 10, sessionTabsOrder: 'added'
   });
   await request('/users/me/workspace-state', 'PUT', {
     sessionTabs: Object.values(fixtures).map(({ id }, index) => ({ sessionId: id, addedAt: index + 1 })),
     controlCenterOpen: false
   });
   ```

4. For **live load**, start three turns together in `RP01`–`RP03` using the normal send API. Re-declare `fixtures` and `request` after navigation if needed. This starts real provider runs and may incur charges. Use an approved test model and disable optional integrations/tools on the disposable account. Keep the other sessions idle for timing. Three accepted POSTs or queued/running badges alone do not prove simultaneous streaming.

   ```js
   const runs = await Promise.all(['RP01', 'RP02', 'RP03'].map(async title => {
     const { id } = fixtures[title];
     const { runId } = await request(`/sessions/${id}/messages`, 'POST', {
       content: `Output 250 numbered lines, each exactly "${title}STREAM <number>: Queue status fixture." No tools and no summary. Finish all lines.`
     });
     return { title, id, runId };
   }));
   console.table(runs);
   const statuses = () => Promise.all(runs.map(async ({ title, id, runId }) => ({
     title, ...(await request(`/sessions/${id}/runs/${runId}`, 'GET'))
   })));
   console.table((await statuses()).map(({ title, status }) => ({ title, status })));
   ```

   Only the selected session owns a run EventSource on the measured page. The other runs continue on the backend, and the app sees shared change/status events. To verify overlap without visiting and warming those tabs, open a second same-origin browser page, copy the `runs` array there, and run the following observer. It opens three additional real SSE connections; record that in the report. Use the same computer for both pages.

   ```js
   const runs = []; // Replace [] with the array printed by copy(JSON.stringify(runs)).
   const streams = runs.map(({ title, id, runId }) => {
     const stream = new EventSource(`/api/sessions/${id}/runs/${runId}/events`);
     const result = { title, first: null, last: null, close: () => stream.close() };
     let replayed = false;
     stream.addEventListener('run.snapshot', () => { replayed = true; });
     stream.addEventListener('message.delta', () => {
       if (!replayed) return;
       result.last = Date.now();
       result.first ??= result.last;
     });
     for (const event of ['run.completed', 'run.failed', 'run.cancelled', 'error']) {
       stream.addEventListener(event, result.close, { once: true });
     }
     return result;
   });
   // After sampling, inspect each first-to-last delta window and close observers.
   // console.table(streams.map(({ title, first, last }) => ({ title, first, last })));
   // streams.forEach(({ close }) => close());
   ```

   Confirm that the loaded batch's `at` timestamps (epoch milliseconds) fall inside the intersection of all three live-delta windows. Restart **completed** runs between sampling batches as needed. Do not mix idle samples into loaded results or discard individual slow samples. If the provider queues or finishes too quickly, record that batch as not verified under load.

## Measure input to visible content

Paste `chat-responsiveness.browser.js` into the Chromium DevTools console (or save it once as a DevTools Snippet), after verifying the isolated URL. The probe listens to trusted input without changing app state. Call `chatResponsiveness.arm('local')`, `chatResponsiveness.arm('warm')`, or `chatResponsiveness.arm('cold')` to select the category. `chatResponsiveness.ready()` says whether its last action settled, and `chatResponsiveness.arm(null)` pauses capture. Use the **foreground app**, undocked DevTools if necessary, with ten visible fixture tabs. Run an idle baseline and a separate loaded pass from fresh probe state.

| Mode | Procedure | Required visible result | p95 budget |
| --- | --- | --- | --- |
| Local | On idle `RP04`, focus an empty composer, `arm('local')`, type `x`, wait for the control to react, then Backspace. Repeat 20 times without sending. Keep other sessions streaming for the loaded pass. | The draft shows `x` and the app enables/displays the Send button. The browser's native value update alone does not count. | ≤ 50 ms |
| Warm | Visit idle `RP04` and `RP05` once and wait for their detail requests. Arm `warm`; alternate clicking those two tabs at least 20 times, waiting for each to settle. Avoid history scrolling and keep the change connection healthy. | The selected tab and a canonical, matching `RPxx-` message intersecting the transcript viewport. | ≤ 100 ms |
| Cold | Start each batch with a full navigation to the already authenticated `/?session=<RP04 id>` page to reset the app's transcript cache. Wait for its own tail to render, then arm `cold`. Click each of `RP05`–`RP10` once per batch, waiting for each to settle. Accumulate at least 20 clicks; use `checkpoint()` before leaving the page, rerun the snippet on `RP04`, call `restore()`, and re-arm. | Same visible-message condition; the destination had not been opened since the full navigation. Excludes startup, login and browser cache teardown. | ≤ 300 ms |

Call `chatResponsiveness.report()` for counts, raw observations, misses and nearest-rank p95 per mode; `chatResponsiveness.report({ enforce: true })` throws for any armed mode with fewer than 20 samples, a missing result, or a budget miss. `copy(JSON.stringify(chatResponsiveness.report(), null, 2))` exports the result in Chromium. A timeout is a recorded miss, not a discarded outlier. Timing starts at the trusted interaction's browser timestamp and ends at the first animation frame at which the expected DOM is visible; this is a frame-aligned DOM/layout proxy, not a compositor paint timestamp or hardware input latency. Warm/cold classification comes from the controlled sequence, not timing guesswork; use a separate Network inspection pass if needed to verify request/caching behavior.

For REST evidence, capture a separate DevTools Network pass with Preserve log enabled and no throttling. Compare the same `GET /api/sessions/<id>?historyPreview=true&firstView=true` destinations across scenarios; record status, TTFB, total duration, transfer size and `Server-Timing` if present (see [development guide](../../../docs/development.md#checks-migrations-and-evaluations)). Record deferred `viewMetadata=true` requests separately. Match requests to the clicked session rather than treating the first completed request as the transcript, and do not manually fetch or prewarm cold destinations in the timing run. The REST, frame and Agent timings are diagnostic; only chat input-to-visible samples use the p95 budgets. Do not retain headers, bodies, or unredacted HAR files.

## Compare a live Browser with its view hidden

Run the visible and hidden batches separately, first without provider load or Agent faults so the comparison isolates the Browser. Use the same user, viewport, session set, remote page and split ratio. Keep the Chat pane and all ten tabs visible. Use only a paired disposable Linux dev Agent with the [Browser integration enabled](../../../docs/user/browser.md#browser-einrichten); select that same Computer on `RP04`.

1. Copy the animated fixture into the **running isolated backend's temporary docs directory**. It contains no secrets, serves no external resources, and uses no extra process or port. In this Compose topology the Agent can reach `backend` over the private stack network. The first command prints the fixture URL using the actual internal port. On a different topology use an equivalent test-only HTTP URL reachable from that Agent. Do not copy the fixture to a shared instance or publish the dev port for it.

   ```sh
   ./scripts/dev.sh compose exec -T backend sh -ec '
     docs="$MATO_LOOP_STATIC_DIR/docs"
     test -d "$docs"
     cp /workspace/apps/frontend/tests/chat-responsiveness-browser.html "$docs/chat-responsiveness-browser.html"
     printf "http://backend:%s/docs/chat-responsiveness-browser.html\n" "$MATO_LOOP_BIND_BACKEND_PORT"
   '
   ```

2. On `RP04`, open **Control Center > Browser** (use **App hinzufügen** if needed), enter the printed URL in **Webadresse**, and wait for the fixture to show. Type a unique harmless value into **Unsaved marker** inside the streamed page. Record its page-instance marker, current counter, and `browserId` from the exact `/api/browsers/<integrationId>/view` WebSocket URL in DevTools Network (Preserve log). Record IDs only, not request headers. Keep the default scale/fit and make sure the frame is not covered by a dialog.
3. Before and after each visible sampling batch, pause timing (`chatResponsiveness.arm(null)`) and run `await chatResponsiveness.sampleBrowser()`. Require `live: true`: visible viewer canvases showed at least two of the fixture colors. A nonempty canvas, cached last image, WebSocket upgrade or frame packets with no painted result do not qualify. Also observe the counter move. Select `chatResponsiveness.scenario('browser-visible')` on a fresh probe before arming timing. For local samples type in the **chat composer**, not into the remote canvas. For warm/cold samples start every timed click from `RP04` with the live viewer visible. Return to `RP04` unmeasured between clicks (`arm(null)`), and let the live view settle before rearming. A session switch is measured to the destination transcript, **not** to the destination's Browser; it need not have a Browser tab. Prewarm `RP05` for warm samples; for a cold batch still open `RP05`–`RP10` once per full navigation, with only the returns to `RP04` unmeasured. Use checkpoints across navigations and confirm the visible condition again after each navigation.
4. With the same remote page open, switch the Control Center to **Session** without closing the Browser tab; this keeps the split geometry comparable. Require `hidden: true` from `sampleBrowser()` before and after the batch, and collect separately with `scenario('browser-hidden')` on a fresh probe. Repeat the same navigation pattern. Optionally compare the collapsed Control Center separately using **Control Center schließen**, which changes layout. Do **not** click **Browser schließen**, the Browser tab ×, a remote tab ×, or reload the remote page. Restore the Browser on `RP04` afterward: require `live: true` again, the same running Browser ID where a new handshake is observable, the same page instance and unsaved marker, and a counter higher than the pre-hide value. The restored marker and moving frames distinguish a surviving remote document from a cached image or a browser restarted at the same URL. No assertion is made that the hidden viewer consumes zero remote resources or receives no packets.

The probe checks the expected canvas visibility at the start of each timed Browser-scenario action and records a mismatch as a miss. Pixel checks are outside chat timing; report them alongside the chat p95 rather than folding any slide open, attach, first-frame, or remote navigation time into the chat budgets. Record missing frames or lost remote state as Browser acceptance failures even if the chat p95 passes. Restore the Control Center to its previous state and remove only the temporary fixture after collecting the evidence:

```sh
./scripts/dev.sh compose exec -T backend sh -ec 'rm -f -- "$MATO_LOOP_STATIC_DIR/docs/chat-responsiveness-browser.html"'
```

## Measure chat separately during Agent delay or reconnect

Close the Control Center for this comparison so it is not also a Browser test. Use the **dedicated** paired `matoloop-agent` in this isolated Compose project, not the host Agent serving this chat, a shared computer, or an active work session. In the timing page select it on `RP04`–`RP10` with the normal Computer picker; use the General profile and leave the working directory unset. Confirm the healthy baseline first. Only the stack owner should introduce the fault. The recipe temporarily freezes that one test container, leaves frontend/backend/database running, and does not change networking, pairing, credentials, permissions, or files. Skip it if the test-container identity or permission to interrupt it is uncertain.

1. On a separate authenticated page, get the exact Agent ID and its advertised home path through the normal owner API. Run one bounded, read-only listing of that test Agent's home. Use the same request during each fault interval; do not dump names or file contents. A server-side `filesystem.list` dispatch uses the actual Agent, unlike a delayed browser HTTP response. The status check runs outside the timing page and does not warm any chat transcript.

   ```js
   const agentId = ''; // Set to the disposable Computer UUID from Settings.
   const agentState = async () => {
     const response = await fetch(`/api/execution-agents/${agentId}`, { cache: 'no-store' });
     if (!response.ok) throw new Error(`Agent state: HTTP ${response.status}`);
     const { connected, lastSeenAt, homeDirectory } = await response.json();
     return { at: Date.now(), connected, lastSeenAt, homeDirectory };
   };
   const healthy = await agentState();
   if (!healthy.connected || !healthy.homeDirectory) throw new Error('Expected the healthy test Agent and its home directory');
   const listAgentHome = async () => {
     const query = new URLSearchParams({ scope: 'filesystem', execution_agent_id: agentId, path: healthy.homeDirectory });
     const startedAt = Date.now();
     const response = await fetch(`/api/workspace/entries?${query}`, { cache: 'no-store', signal: AbortSignal.timeout(30000) });
     await response.arrayBuffer();
     return { startedAt, endedAt: Date.now(), status: response.status };
   };
   console.log(await listAgentHome()); // Require HTTP 200 before testing.
   ```

2. For **delay**, arm the desired mode with `scenario('agent-delayed')` selected first. Run the command below in a separate terminal; start the read-only request as soon as the terminal prints `paused_at`, and exercise chat before resuming the Agent. Require that the listing remained pending across the timed actions and returned HTTP 200 after unpause, with no changed connection timestamp. Repeat bounded batches rather than leaving the Agent frozen. Start the listing from the observer without foregrounding it on the measured window during sampling.

   ```sh
   (
     set -eu
     paused=0
     trap 'if [ "$paused" = 1 ]; then ./scripts/dev.sh compose unpause matoloop-agent; fi' EXIT
     trap 'exit 130' INT
     trap 'exit 143' TERM HUP
     ./scripts/dev.sh compose pause matoloop-agent
     paused=1
     printf 'paused_at=%s\n' "$(date +%s%3N)"
     sleep 8
     ./scripts/dev.sh compose unpause matoloop-agent
     paused=0
     printf 'resumed_at=%s\n' "$(date +%s%3N)"
   )
   ```

3. For **reconnect**, use a fresh `agent-reconnecting` report and the same command with `sleep 55` in place of `sleep 8`. Poll `agentState()` on the observer for `connected: false` before taking samples in this interval; a slow listing alone is not evidence that the actual Agent disconnected. Sample chat while the interrupted connection is unavailable, including the recovery transition if it overlaps; record the exact observed windows. After unpause require `connected: true`, a new `lastSeenAt` for the same ID, and a successful home listing again. If the stack did not detect the outage, report reconnect as unverified, not as passing. If the command is interrupted, verify the container is no longer paused; if necessary, the stack owner can restore that same container with `./scripts/dev.sh compose unpause matoloop-agent`.

Apply the **same 50/100/300 ms p95 budgets** to each scenario with at least 20 eligible observations per mode. Compare each probe interval (`at` through `at + ms`) to the independently observed fault interval, using a common host clock. For delay, use the overlap between the paused interval and the pending listing. For reconnect, bracket the outage with `connected: false` status readings; do not infer it from the sleep duration alone. Export evidence per batch before combining results; do not mix samples taken outside the condition with its p95 or silently discard slow observations. Browser DevTools offline/throttling or blocking the Browser `/view` socket does not establish a Computer Agent outage. This tests UI independence from a delayed/unavailable Agent; the read-only request completion time and Agent reconnect latency are reported separately, with no chat budget applied to them.

## Verify reconnect and transcript fidelity

- With a foreground live run showing several numbered lines, keep the same session selected and use DevTools Network Request Blocking on its exact `/api/sessions/<id>/runs/<runId>/events` URL. If enabling blocking does not close the existing request, briefly switch DevTools network to **Offline**, allow the stream error to register, then return **Online** and remove the block before retries are exhausted. Do not stop or restart any service. Record the failed or interrupted SSE and a new connection to the **same run ID**; verify the new EventStream receives a `run.snapshot` while the run is still active, followed by new deltas. Offline also interrupts account changes; check that `/api/events` resumes if it was affected. If only a finished run was recovered, repeat while streaming. Do not mix samples from the artificial outage with steady-state p95; after recovery, run the timing sequence with other runs still active.
- While reconnecting and after recovery, check a local draft still accepts edits and stays session-scoped. The assistant answer should recover its earlier lines, append new lines without duplicating them, and settle to one canonical answer. Compare the final response after reload; separate provider failures to obey the numbering prompt from UI data loss. Confirm all ten tabs persist.
- In a separate fidelity pass, open a fixture's `middle` URL. Confirm the exact `RPxx-0200` row is visible, inspect its rendered list and fenced JSON, and page older messages. Read away from the latest position, switch tabs and return, and confirm the same reading anchor is restored. Check **Zu den neuesten Nachrichten** returns to the recent tail. Also switch rapidly among three tabs and check that a slow or cancelled response never displays another tab's transcript.

This exercises the actual browser, API, database, change stream, and (when run with approved live load) provider. The seeded history does not simulate historical tool calls, attachments, or real provider turns, and a single operator/foreground browser does not establish server throughput, mobile behavior, or production performance. Do not run this against a shared stack or real user account; teardown is owned by the stack owner.

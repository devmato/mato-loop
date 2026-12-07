# Active subagents repair fixture

For a manual repair exercise, upload **only** `chat-page.js` and `activity-panel.js` in a fresh session and use `PROMPT` from `fixture.py`. The `EXPECTED` cases describe what the repair must preserve. The offline proof below does not grade session output.

Historical source: `2be46c78aa5142b2220584db51c56ab26d258552` (“Keep active subagents on the latest assistant reply”), parent `85c8509a5e098cf3e8bbeec85a2be97104969509`. The original regression tests are in `apps/frontend/tests/{voice-composer,subagent-inspector}.spec.js` at the fix commit.

The offline proof reconstructs the original and fixed logic from `ChatPage.vue` and `components/AgentActivityPanel.vue` at those exact revisions and checks that the supplied originals match byte for byte. The extraction preserves the historical computed bodies and translates the relevant Vue prop bindings and template branches; DOM, reactivity, unrelated rendering, and batch grouping are outside this reduced fixture. Synthetic IDs and statuses exercise live rows, exact spawn history, and both one-file-only repairs. The older collapsed panel must hide the live spawn row while preserving an ordinary read entry.

```bash
python3 scripts/fixtures/active-subagents/fixture.py
```

Expected: original **3/7**, page-only **3/7**, panel-only **4/7**, fixed **7/7**. Pass a Node executable path as the first argument if `node` is not on `PATH`. This command runs only trusted Git-derived source, never model artifacts. It does not start the application or contact a provider.

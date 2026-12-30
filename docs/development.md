# Development and Documentation Maintenance

Use `./scripts/dev.sh` from the repository root for all development containers, checks, tests, and migrations. Production Compose files are deployment templates, not development environments.

## Start and inspect

```bash
./scripts/dev.sh up --build -d
./scripts/dev.sh status
./scripts/dev.sh logs backend
./scripts/dev.sh logs matoloop-agent
./scripts/dev.sh doctor
```

Requirements on the development host are Bash, Python 3, Git, sha256sum, and Docker Engine/Compose with volume subpath support (`volume.subpath` in Compose). The consolidated storage layout has been validated with Engine 29.7 and Compose 5.5. `up` starts detached, waits for service readiness (up to 15 minutes), and prints the worktree, stack name, Web UI URL and API URL. `-d` remains accepted but is redundant. Use `logs` to follow output. The handbook is at `/docs/` on the Web UI and OpenAPI at `/api/docs` on the backend. `up --pwa --build` enables the installable web-app development mode. Mobile PWA tests require HTTPS.

Python and frontend sources reload from the repository mount. Agent Python changes restart its in-memory runtime, including running browsers; durable Agent data and profiles remain.

### Embeddings

`./scripts/dev.sh up` leaves embeddings off. Chat and keyword search in memories
and sessions still work. Semantic retrieval and building new vectors are paused;
existing vectors are retained. The database still uses pgvector. Production
configuration is unchanged.

Use `./scripts/dev.sh up --embeddings` to enable the worktree's Infinity service
and backend vector processing when developing semantic retrieval or running the
`context-search`, `project-context`, or `session-summary` retrieval evaluations.
`./scripts/dev.sh doctor` reports `embedding: disabled` as healthy when embeddings
are off and reports an error if they are enabled but unavailable.

For an existing stack, run the following from the intended worktree to return
to the default mode. A plain `up` does not stop a previously running embedding
container on its own.

```bash
./scripts/dev.sh stop embedding
./scripts/dev.sh up
```

This keeps the database, volumes, and shared model download cache. Older stacks
that still use their original checkout can stop the service with that checkout's
own `./scripts/dev.sh stop embedding` without migrating the stack.

## Parallel worktrees

Run the same commands inside each worktree. `dev.sh` derives the project name from the checkout path; Docker assigns available host ports. `up` and `status` show the current URLs through `docker compose port`. Ports can change when containers are recreated, including after `down`. Container ports remain 6020 and 10020; set explicit host ports in `.env.dev.override` only when stable URLs are needed.

Each project has its own containers, network, instance volumes, installed dependencies, development image tags and session cookie name. Only reproducible downloads are shared between worktrees of the same Git repository. Agent state and pairing use a private subdirectory of the project-local `app_data` volume; source code remains bind-mounted for live reload. `status` shows the checkout, URLs and service health; `doctor` additionally checks backend/frontend responses, pgvector and embeddings. Commands reject a project whose containers or instance volumes belong to another checkout, and shared caches with missing or foreign repository labels.

The first Web UI visit offers the normal account setup. Create a separate test account, configure a model, and enable the integrated computer under **Administration > Computer**. Its Agent starts and pairs automatically on first use. Existing accounts, provider credentials and pairing state are not copied. Starting a container does not prove that its Agent is paired; inspect `logs matoloop-agent` when testing Agent functionality. See the [handbook](user/index.md) for application configuration.

Configuration precedence is shell environment, `.env.dev.override`, then tracked `.env.dev`. The path-derived project name is the default. Use `.env.dev.override` for deliberate instance overrides, for example:

```dotenv
MATO_LOOP_COMPOSE_PROJECT_NAME=mato-loop-my-task
MATO_LOOP_HOST_BACKEND_PORT=16020
MATO_LOOP_HOST_FRONTEND_PORT=16021
```

Choose unused host ports and unique project/image names. Relative bind paths resolve within that checkout. `compose` accepts `-f <overlay>` and `--profile <name>` before its subcommand; configure instance overrides in the file above rather than passing project/directory/environment-file flags. `config --format json` is available for automation. Resolved configuration can contain credentials; do not publish its output.

On Windows, run `dev.sh` from Git Bash with Docker Desktop, Git and Python available.
Worktree labels use the absolute Windows path; stacks created with a different
path representation are not automatically adopted or removed.

Existing stacks are not adopted automatically. Keep an older stack on its original checkout and development script until you deliberately migrate it. For new development, start an isolated stack and use the normal account/model/Agent setup; do not reuse an old project name or Agent state. To preserve old application data, back it up and restore it into a separately verified isolated instance. Unlabeled or foreign volumes are rejected, not relabeled or deleted. Before moving a checkout, remove its containers from the old path; the new path derives a different stack name.

`dev.sh check` and `test` mask installed dependency environments with temporary anonymous volumes removed with their containers. Frontend checks also mask `.quasar`, `dist`, and `.yarn`, so they cannot overwrite a running dev server's generated files. Downloads still use the repository cache. Start the full stack only for checks that need it. A documentation-only `compose run --no-deps backend` needs neither the Agent nor exposed service ports.

Agent tests use a disposable source copy inside the container, including current uncommitted code and a host-resolved version stamp. Only that copy is made readable to the isolated browser user; private checkout permissions remain unchanged and external worktree Git metadata need not be mounted.

Backend and Agent containers keep Python bytecode and lint/test caches under `/tmp`. Frontend `node_modules`, `.quasar`, `dist`, and `.yarn` use volume subpaths. Generated file contents therefore stay outside the host checkout. Docker may create empty mountpoint directories there; their parent remains user-owned and they contain no generated host files. Existing root-owned host artifacts are not repaired automatically.

## Data

The selected Compose project owns exactly three named volumes:

| Volume | Contents |
| --- | --- |
| `db_data` | PostgreSQL database |
| `app_data` | `backend/` files and secrets, `agent/homes/` private homes and UID ledger, `agent/provisioning/` shared launcher control, and opt-in `teams/` relay state |
| `dev_data` | `backend/` and `agent/` installed environments; `frontend/` dependencies, Yarn install state, Quasar state and build output |

Only the backend and the integrated launcher share `agent/provisioning/`. Workers use a non-editable installation; the development watcher reads the Agent source from a private read-only mount. One-off Agent checks and tests use a separate service without access to homes or provisioning. Before `up`, `run`, or `create`, `dev.sh` runs the source-free `storage-init` helper to create the required subpaths. It does not copy or delete existing data.

`dev.sh` derives a shared cache prefix from the absolute Git common directory, so linked worktrees share downloads but independent clones do not. One external `download_cache` volume contains separate `uv/`, `yarn/`, and `embedding/` subpaths. Repository and cache-kind labels are verified before use; missing caches are created only for `up`, `run`, or `create`. Compose teardown cannot delete this external volume. Installed environments stay isolated; Python uses copy mode across volumes. Hugging Face authentication and other process caches remain outside the shared Hub directory. Infinity's first model download can take minutes; lexical search remains available during embedding degradation. Do not store credentials in the download cache or manually remove cache files while clients are running.

`stop` stops services; `down` removes containers while retaining data. **`reset-storage` removes containers and configured instance volumes, including accounts, database, secrets, backend files, Agent state, pairing and the Agent workspace.** It prints the affected instance and requires typing its project name. Non-interactive callers must explicitly pass `reset-storage --yes`. `down --volumes` also requires confirmation. Both retain shared caches. Never use these commands as incidental cleanup. After a reset, set up the account and enable the integrated computer again. Host bind directories are not deleted or migrated automatically.

### Reclaim worktree storage

For agent-driven task completion through `git-finish` ("Abschließen"), follow the [repository completion rules](../AGENTS.md#development-environment): after successful checks and local integration, stop and fully clean the verified current separate task worktree's stack unless the user requests retention. **This deletes its instance data, including database, accounts, secrets, Agent pairing and workspace.** The main/project checkout, checkouts on `develop`, other worktrees, shared caches and the Git worktree itself remain untouched. Tool approvals still apply; uncertain ownership or blocked cleanup must be reported without deleting unverified resources. This is an agent workflow, not an automatic UI cleanup hook.

1. Run `./scripts/dev.sh cleanup` to list Compose stacks and labeled worktree volumes without changing anything. Use `cleanup --project <stack-name>` to list one stack's resource IDs. For Docker's host-wide size summary, use `docker system df`.
2. Explicitly stop the intended stack with its own `./scripts/dev.sh stop`. Cleanup refuses running containers; it never stops a stack automatically.
3. Run `cleanup --project <stack-name> --dependencies` to remove its stopped containers and rebuildable dependency/cache volumes, retaining application data. **Use `--all` only to permanently delete the stopped stack, its volumes and networks, including accounts, database, secrets, Agent state, pairing, and workspace.** Back up needed data first. Type the stack name to confirm; `--yes` is only for explicitly authorized non-interactive deletion.

All logic lives in `dev.sh`. It checks container/volume worktree ownership and repository labels and rechecks resource metadata after confirmation. Only the current checkout may use legacy containers/volumes without repository labels; other or removed worktrees require repository labels. Cleanup retains networks without verified repository/worktree labels; they do not block ordinary Compose commands. Unknown containers/volumes are rejected, not adopted. Docker removals never use force, so running containers and attached volumes/networks are protected. Cleanup can be partial if Docker refuses a removal: inspect before retrying. Shared caches, images and host files remain; there is no automatic or global pruning.

### Existing storage layouts

The new `app_data` volume carries the `matoloop.dev.layout=consolidated-v1` label. Starting or creating services against an older `app_data` layout is rejected before initialization, rather than mounting an empty `backend/` directory over existing data. Read-only inspection and explicit teardown remain available. Existing stacks, old per-service volumes, shared download caches, and host artifacts are never migrated or removed automatically.

Use a new `MATO_LOOP_COMPOSE_PROJECT_NAME` for a fresh isolated instance. To retain an older instance, keep its original configuration until it can be explicitly stopped and backed up. Preserve the matching database backup and file ownership. Reinstall dependencies and redownload caches instead of copying installed environments. Never copy another instance's credentials or pairing into a concurrent test stack. Only remove old volumes after verifying the restored instance and explicitly approving deletion. Moving the Git common directory changes the shared cache identity and leaves previous caches untouched.

## Checks, migrations, and evaluations

```bash
./scripts/dev.sh check backend
./scripts/dev.sh test backend
./scripts/dev.sh check frontend
./scripts/dev.sh test frontend
./scripts/dev.sh check matoloop-agent
./scripts/dev.sh test matoloop-agent
./scripts/dev.sh check relay
./scripts/dev.sh test relay
./scripts/dev.sh test rag
./scripts/dev.sh db current
./scripts/dev.sh db upgrade head
```

Omit the target to check/test all components. `test rag` starts PostgreSQL and Infinity, applies migrations, and enables embeddings in the test backend without changing the running application backend. It verifies real hybrid retrieval, trust filtering, and lexical fallback. If no other check needs Infinity, use `./scripts/dev.sh stop embedding` afterward. Normal tests do not require that infrastructure. Rebuild an affected development image after system dependency changes; bind-mounted source does not update installed binaries.

Generate migrations with `./scripts/dev.sh db revision --autogenerate -m "description"`, then review the complete generated diff. See [AGENTS.md](../AGENTS.md) for validation scope and migration rules.

### Measure session first view

Run the backend load check on an otherwise idle development host, without xdist:

```bash
./scripts/dev.sh compose up -d --wait db
./scripts/dev.sh db upgrade head
./scripts/dev.sh test backend tests/session_responsiveness.py --subagent-db -s -q
```

The test uses a disposable PostgreSQL schema, four concurrent agent runs with synthetic tool histories, and scripted Responses replies. It measures an authenticated first-view route in process (no browser, network latency or external model calls), 10 ms event-loop wakeups and full cyclic collection pauses. Compare runs on the same host. The test requires first-view p95 below 300 ms and wakeup delay p99 below 100 ms under load.

The backend excludes objects loaded at worker startup from cyclic scans before opening user data. With the default Python GC thresholds (700, 10, 10), the worker raises the first threshold to 5600 to reduce promotion of short-lived objects. Collection remains automatic. Check peak RSS as well as pauses: unreachable cycles may stay resident longer.

For multi-user checks, pass the scenario inside the test container. Start small and check available host and container memory before increasing load. `SESSION_LOAD` accepts `1/4`, `3/6`, `5/20` or `10/40` (owners/runs), or `neighbor` (one owner reads while another runs four chats). A single reader rotates through its own sessions. Except in `neighbor`, set `SESSION_READERS=all` to add one authenticated reader per owner with an independent p95 check. `SESSION_IMAGES` adds 0–64 tiny synthetic PNGs per active history; this exercises source verification and request preparation, not realistic screenshot sizes. `SESSION_ROUNDS` accepts 2–16. Peak RSS covers the test process only. See [browser acceptance](../apps/frontend/tests/chat-responsiveness.md) for click-to-visible checks.

```bash
./scripts/dev.sh compose run --rm --no-deps -v /opt/mato-loop/backend/venv \
  -e SESSION_LOAD=3/6 -e SESSION_IMAGES=36 -e SESSION_ROUNDS=5 \
  backend sh -lc 'uv sync --frozen && uv run pytest tests/session_responsiveness.py --subagent-db -s -q'
```

In `Event loop lag` warnings, `peak_full_gc_ms` is the total duration of full cyclic collections observed during the slowest wakeup interval. It can overlap `peak_thread_cpu_ms`; do not add them. A low value during a long stall points to other work.

`GET /api/sessions/{id}?historyPreview=true&firstView=true` returns the session identity, archive and read-only state, stored composer settings, Control Center and workspace state, `latestRunId`, `activeRun`, and a smaller initial transcript (`messages`, `contextSummaries`, `nextMessageCursor`). The response is marked with `firstView: true`. `firstView` has no effect without `historyPreview=true`; both existing detail variants are unchanged.

The first-view transcript targets two latest sections, up to 36 non-tool rows and an estimated 48 kB of anchor payload. It preserves tool carriers and their matching results, and uses the existing compact message serializer and retry checks. The budget is not a hard response-size cap: the newest anchor is always included, tool groups are atomic, and context summaries and auxiliary message fields are not counted. Use `GET /api/sessions/{id}/messages?cursor={nextMessageCursor}` to fetch earlier history.

First view omits `lastMessageAt`, `hasUnreadMessages`, `lastUserMessageAt`, `todos`, `userRequestCount`, `latestModelContext`, `effectiveMemoryMode`, `memoryToolsAvailable`, and `memoryUnavailableReason`. Omitted fields are unknown, not empty or disabled. The UI requests `GET /api/sessions/{id}?viewMetadata=true` separately to obtain these fields without fetching another transcript. The normal detail endpoint still returns the combined payload.

On a verified first page, keep `historyCursor` with that exact page, not live edits or older pages. Send it back as `historyCursor` on a warm first-view request. Only when `historyBase` echoes it, append the returned messages to the saved page and reuse its summaries. Always take the new session state and `nextMessageCursor`. Otherwise replace the page. The server rechecks ownership, renders the current bounded window and compares the projected prefix including summaries, tool results and retry state. This saves transfer, not the database read. It does not authorize actions or replace SSE recovery.

Inspect the session API's `Server-Timing` response header to compare equivalent requests. `app` covers routing dependencies through response construction, `db_checkout` covers pool acquisition (including connection setup and pre-ping, not just queue wait), `db_sql` covers driver statement execution and reports the statement count, and `serialize` covers explicitly instrumented payload building and JSON rendering. All durations are in milliseconds. These metrics do not measure transport, streaming bodies, deferred cursor fetches, or all ORM work. Shared background processors log the same timings at `INFO` for iterations taking at least 250 ms and at `DEBUG` otherwise. Timing includes no query text, bindings, request URLs, or user data.

For retained request samples, see [Debug-Zugang](user/debug-zugang.md#diagnoseaufzeichnung). Compare `firstView` and `metadata` variants separately. Named request phases are wall-clock intervals and can include each other, SQL and serialization; do not sum them. `responseBytes` is the uncompressed JSON body size, not the transferred size. To instrument another route, reuse `TimedRoute` and call `capture_request_diagnostic` only after verifying ownership and active debug access. Keep variants and phase names server-defined.

### Relay

The `relay` profile is opt-in. Its checks/tests need no Microsoft credentials,
running backend, or public endpoint. The running service stores its spool and
secret files in this worktree's `app_data/teams/`, not `/tmp` or the shared cache.
Dependency/test output stays disposable.

For an authorized live test, set `MATO_TEAMS_APP_ID` and `MATO_TEAMS_TENANT_ID`
in `.env.dev.override`. Import this instance's secret files over standard input:

```bash
./scripts/dev.sh compose --profile relay run --rm --no-deps -T relay \
  sh -c 'umask 077; cat > /data/teams/secrets/client-secret' < /secure/client-secret
./scripts/dev.sh compose --profile relay run --rm --no-deps -T relay \
  sh -c 'umask 077; cat > /data/teams/secrets/relay-token' < /secure/relay-token
./scripts/dev.sh compose --profile relay up -d relay
./scripts/dev.sh compose --profile relay port relay 3978
```

Use the printed loopback port behind a TLS reverse proxy; do not expose the
backend. `teams-package --help` generates the personal-scope app ZIP. Follow the
[channel handbook](user/kanaele.md#teams-verbinden) for installation and pairing.
Do not borrow another instance's registration secrets, spool, users or pairing.

```bash
./scripts/eval.sh help
./scripts/eval.sh prompts --help
./scripts/eval.sh session-cache --help
./scripts/eval.sh file-tools --help
./scripts/eval.sh project-context --help
./scripts/eval.sh session-summary --help
./scripts/eval.sh memory-extraction --check
./scripts/eval.sh coding-comparison --help
./scripts/eval.sh browser-performance --help
./scripts/eval.sh shell-decider --check
```

Evaluator arguments are forwarded unchanged. Some targets use the running backend; check each target's requirements. Shell-decider adds the evaluation-only Compose overlay and builds its image on demand. Some evaluators write raw outputs under ignored `data/` paths; link published conclusions from the [documentation index](index.md).

`./scripts/eval.sh prompts` uses the harness prompt builders for general cases. The default layout keeps tool guidance in a host update after the user message, not in the system prompt. Explicit A/B variants still change the tested layout or wording. The evaluator sends synthetic Chat Completions requests; it does not exercise Codex transport or end-to-end harness permissions.

To check Arcane tool selection against an OpenAI-compatible test model, run `./scripts/eval.sh prompts --base-url <test-endpoint> --model <model-id> --case arcane_create --case arcane_deploy --case arcane_update --case arcane_verify`. These cases offer the project schemas alongside generic Docker actions and shell access. They evaluate the next call from synthetic inputs, not discovery or a live deployment. Only the model is contacted.

`./scripts/eval.sh tool-latency --confirm-provider-charges` makes paid requests
to the isolated instance's default tool-capable text model. It compares simulated
inbox summaries with hypothetical enriched summaries, scores a synthetic answer,
and compares stable versus changed synthetic tool schemas. Tool calls have no
external effects. Four- and eight-way timing uses simulated delays, not the
production scheduler or Microsoft Graph. Results are printed to standard output;
this is not an end-to-end voice, permissions or production-quality benchmark.
Use `--trajectories-only` after the confirmation flag to skip the cache probe.
The output reports whether the adapter forwards the cache key; when it does not,
the provider's automatic routing and cache isolation are uncontrolled.

`./scripts/eval.sh voice-latency --confirm-provider-charges` compares synthetic two-phase
and direct realtime responses using the isolated running backend's selected
realtime model. It requires exactly one active user and runs six synthetic text
inputs twice each, with empty and 16-message synthetic history in alternating
variant order (48 sessions). Task calls receive simulated results and
never execute tools. It reports first audio and tool-call timings and whether
audio preceded a tool call. This paid WebSocket provider probe omits microphone,
VAD, WebRTC playback, real task admission and ongoing audio conversation; it cannot
establish end-to-end voice latency or tool correctness. The live adapter offers
voice functions, not the agent's tool catalog.

### Synthetic audio conversations

Use `./scripts/eval.sh voice-dialogue --help` on a running, disposable worktree
stack with a single active administrator. Configure the instance's local voice
stack with `Whisper-Large-v3-Turbo`, `qwen4-35b-a3b`, `pocket-tts` and voice
`juergen`. The caller uses `jane`. Use local IP-based API URLs. The optional
goal-driven caller uses `nemochonk-nano-95b-a7b-preview` with the goal and the
dialogue it heard, not the test oracle or internal tool results.

```bash
./scripts/eval.sh voice-dialogue prepare
# Set INPUTS to the printed voice-inputs-... directory name.
./scripts/eval.sh voice-dialogue --inputs "$INPUTS" recent interrupt music orientation speech
./scripts/eval.sh voice-dialogue --caller-url "$NEMO_URL" nemo patient impatient
# Paid: only with an approved test budget and an enabled OpenAI Realtime model.
./scripts/eval.sh voice-dialogue --openai --confirm-provider-charges --max-calls 2 --inputs "$INPUTS" recent interrupt
```

`prepare` stores fixed synthetic stimuli and hashes under the backend container's
temporary directory. Reuse that set on both transports before and after a change.
Prepare a fresh set for newly added sentences. Compare `read` and `again` to
check two different requests to replay the same reading; score each separately.
Do not use real recordings. Run serially. Each case creates a disposable synthetic
owner with seeded chats and removes its data on exit. It drives the coordinator
in a separate process, not the browser: paced PCM frames or a WebRTC audio peer
(an isolated `uv` dependency overlay). The actual speech providers and navigation
run; work admission is intercepted with synthetic task results. No home devices,
real work or administrator sessions are part of the task fixtures. Monitor the
total number of paid attempts across invocations; the cap is per invocation,
not an account spending limit. Paid cases have a 75-second test deadline before
teardown. Use the existing provider credential, never put a key on the command line.

Compare JSON lines for input, transcription, response phases, playback and
persisted session selection. `firstAudioMs` measures received audio, including
acknowledgements. `contentStartMs` is a server-side timing hint for a possible
answer, not proof of useful speech. Review the transcribed output for omissions
and recognition errors. `direct` checks opening in one turn; `clarify` allows a
second utterance if asked. `ok` covers the named checks only, not pronunciation,
all semantics, hardware playback or the correctness of a real agent's work.

For voice acceptance, prepare the worktree database with `./scripts/dev.sh db upgrade head`
and run `./scripts/dev.sh test backend --voice-db`. These tests use simulated
providers. Repeat the following on an isolated test account with each configured
audio path (internal stack, OpenAI API and Azure Realtime). Use different phrasings and
real microphone input, including a second speaker. Check audible output, tool
selection, the actual session/run records and playback receipts independently.

1. Reproduce the desktop update case. Ask about the last chat during a new
   run. Hear current work, not the previous result, then the pending approval.
2. Keep three chats active. Distinguish the open chat, the discussed chat and
   a third chat's result. Check that follow-ups reach the intended run.
3. Create standalone and project chats with an initial task. Reject a wrong
   project suggestion. No chat or work may start before confirmation. Try
   “Meito-Loop” followed by “MatoLoop” and an ordinal in a retained list.
   Verify the selected project, not just the spoken response. Include two chats
   with the same title. Compare selection by ambiguous name and by position.
4. Discuss a task, correct it and delegate it to a new chat. Check the original
   instruction and authorized excerpts. Do not copy unrelated dialogue.
5. Select an allowed profile and work model by position after playback. Check
   that a reordered catalog keeps the original target and that a replaced model
   cannot be confirmed. Verify a reasoning change, unchanged running task and
   updated next run. Do not access a local draft,
   upload an attachment or change the execution computer or directory.
6. Converse during work. Expect meaningful milestones, not individual tool calls.
7. Compare TV, noise, side conversations, incomplete phrases and direct replies.
   Include a second speaker saying yes during and after a confirmation. Record
   false interruptions, missed speech and unintended actions.
8. Interrupt a reading and resume at the unconfirmed segment. Interrupt a
   direct reply and return to its question. Neither should stop work.
9. During playback answer another chat's question or approval. Test incidental
   assent, explicit one-time consent, an intervening UI decision and resumption.
10. Correct a running task, enqueue independent work and change chats. Confirm
    that stopping one named task leaves the others running.
11. Disconnect during admission. Verify one run and no stale permission.
12. Enable focus, retrieve missed events explicitly, then disable focus. Verify
    the original full answer is still available after hearing a summary, even
    when a visible desktop chat suppressed the push notification.
13. Work hands-free for an hour with AirPods and a locked iPhone. Check audio
    routing, mute, session changes, background replies, loss of control and teardown.
    Start music in another app first. Check interruption and whether the
    player resumes after disconnect. Remove the
    headset and interrupt with a call; check for unintended speaker output or
    microphone restart. Separately record a message with music playing. Check
    stop, cancellation, interruption, failure and the five-minute limit, audio
    recovery, WAV preview, direct send, sending from a draft and automatic
    transcription. Compare with the web recorder.

For OpenAI, use a test API project with approved billing. Sync the existing
OpenAI API provider and enable a tool-capable Realtime model. Verify the shared
voice picker, model-specific voice and WebRTC negotiation without a separate
chat controller. Compare speech-stop, final transcript and routing timestamps.
Use synthetic data, not a customer's recording.

For long conversations on each transport, cross two `voice.compacted`
boundaries. Correct an early constraint, change topics and delegate. Compare
the original wording and the delivered context, not just the spoken recap.
Switch sessions and verify that inherited sources cannot be forwarded. Check
compaction failure without substituting a working model or replaying effects.

In a parked car, test each voice path with a locked iPhone. Reject the old
grant, decline the new opt-in, then explicitly enable it on the phone. Check
chat creation, switching, background results, a harmless one-time approval
and an action requiring the phone. Verify that revocation after a switch,
loss of the car scene and cancellation during negotiation stop the call and
release the microphone. Check music during speech and silence on the car route.

Correlate Debug MCP events with the [voice contract](harness.md) and actual
session records. Record time to useful speech separately from acknowledgements.
A playback event alone does not demonstrate audible output. Mark unavailable paths as untested.

Run `session-cache` only on an isolated worktree backend. Select an active, idle test account with `--user-id`. The initial administrator or a standard user can run the evaluation. The evaluator acts with that account's permissions. Use the same account for both measurements.

For the profile and reconnect scenario, pair two computers and select a default computer. Put a distinct, test-only `cache-marker.txt` in the other computer's home. Approve only the expected read when prompted in the test account. The scenario sends a long session, a multipart PNG and a text follow-up, visits all 20 directed profile switches, then asks the operator to disconnect and reconnect the second computer. It checks answers, run profiles, the offline error, unchanged paid-send count and read binding. The 95% warm-prefix check includes the first chat attempt after reconnect, before the tool result. Missing counters cannot pass; a provider miss alone does not establish a client regression. See the [cache contract](harness.md#prompt-construction-and-cache-stability).

Configure the hard budget **before** starting the run. With the backend running, initialize a new campaign ledger in its persistent dev volume (both numbers below are zero; substitute authorized Codex/Copilot counts only). Set `MATO_LOOP_CACHE_EVAL_LEDGER=/data/cache-campaign.sqlite` in the worktree's `.env.dev.override`, then recreate the backend. The ledger covers the whole dev backend, including retries, titles and Copilot account lookups. Do not use a shared or production instance. A full profile matrix alone requires at least 21 model calls; Copilot also makes account lookups.

```bash
./scripts/dev.sh compose exec -T backend uv run python -c "from mato_loop_backend.session_cache_eval import initialize; initialize('/data/cache-campaign.sqlite', 0, 0)"
./scripts/dev.sh compose up -d backend
./scripts/eval.sh session-cache --adapter openai-compatible --model <enabled-model-id> --user-id <test-user-uuid> --marker <test-marker>
```

For an OpenAI-compatible endpoint, add `compatible=N` to `initialize` with the authorized number of sends. This separate budget defaults to zero. Use `--adapter openai-compatible --model <enabled-model-id> --long-history --tool-rounds 3 --follow-up-transport http` with the test account to compare the persisted follow-up after three sequential reads. This takes at least five model requests. WebSocket modes require Codex or Copilot.

Remove the ledger setting and recreate the backend after the run. The JSON report records observed usage, pass/fail and campaign send counts; neither is an invoice.

For a prompt-assembly change, run the serialized request tests first. In the isolated development stack, exercise the same synthetic tool sequence and follow-up with the enabled Codex and Halogen models. Include a rule change between tool rounds and activity in a separate project session. In Debug MCP, compare the retained input prefix, provider-reported cached and total input tokens, and time to first signal. Record compaction and revoked access separately. A provider miss is not evidence that the client changed the prefix.

For long coding histories, use `--long-history` instead of `--marker`. The evaluator seeds synthetic `shell_run` results without executing commands. It selects a configured default computer and checks the recorded computer on each run. The third follow-up adds text to trigger compaction on a small enough window. Run at least four follow-ups to measure both the first post-checkpoint request and the next warm follow-up. `--history-batches` adjusts the seed for the tokenizer. A run must exceed 100,000 **provider-reported** input tokens. Ordinary follow-ups must preserve the previous serialized prefix and reach 95% measured coverage. Report the first request with the new checkpoint separately. Each checkpoint must have provider-reported cache reads for the accepted prefix summary. Rejected attempts and missing counters do not count.

For an image-input model, use `--long-history --media-rotation` without `--tool-rounds`. Budget one chat request per `--history-turns` (default 5), plus retries and compaction. Allow at least 3, 4, 6 or 10 turns for an 8-, 16-, 32- or 64-item window respectively. The evaluator checks the turn budget before sending requests. It seeds an inventory reference in the first batch, fills the window with eight synthetic PNGs per turn, then sends one more PNG and a text follow-up. The last response must return the original reference and the final image's two colors in order. Check `referenceRetained` and `latestImageMatched` separately. No extra inference or judge is needed.

Inspect `cacheComparison` and `checkpoints`: under pressure a ready draft can produce a `media-rotation` checkpoint. A `rotation-only` result tests eviction but not recall across compaction. Adjust `--history-batches` to obtain a separate `post-checkpoint` result. The image that triggers rotation is not a warm-prefix check; the text follow-up is, unless the checkpoint changes.

Compare identical workloads by summing `chatAndCompactionUncachedInputTokens` across records. Each turn counts its recorded chat and compaction attempts once, including background work charged to the initiating turn. Do not add `uncachedInputTokens`, `compactionUsage` or `acceptedSummaries` again. Only after the last turn, allow up to `--run-timeout` seconds for pending usage to settle. Pending attempts or missing or invalid counters make the total unknown (`null`) and fail the run. These observations do not establish savings.

Compare `inputTokenSource`, `timeToFirstSignalMs`, `contextPreparationMs` and the two thread CPU samples (`historyLoadThreadCpuMs`, `projectionThreadCpuMs`). These are not total process CPU or worker time. Compare `chatAttempts` with `scenarioSends` for the isolated run, not the cumulative `campaignSends`. Ledger kinds distinguish WebSocket `full` and `delta`, tracked HTTP `model` requests and `auxiliary` traffic. Keep other backend traffic out of the measurement.

For a provider reconnect rather than a computer reconnect, run `./scripts/eval.sh session-cache` with `--adapter openai-codex --model <enabled-model-id> --user-id <test-user-uuid> --long-history --tool-rounds 5 --follow-up-transport reconnect`. Use `--adapter github-copilot` for a supported Copilot Responses model. Budget at least seven model calls for five reads, plus account requests. Use the same model, privacy settings and workload on both revisions, with separate output paths and no other traffic.

Transport checks size the seed relative to the model's compaction trigger. Adjust `--history-batches` if needed: the last sequential response must report at least 20% of the trigger and stay below it. Keep compaction and background preparation out of these measurements. Compare `delta` (immediate follow-up), `reconnect` (wait past the backend's socket idle timeout) and `http` (disable provider WebSockets first). The evaluator checks the actual send sequence, answer, prefix and coverage. Each sequential read round after the first must preserve the input prefix. Inspect `roundUsage[].cacheComparison` alongside the send ledger to distinguish input changes from output replay and connection loss. Compare reported uncached tokens separately from the transfer mode; reconnect also changes elapsed time.

`memory-extraction` evaluates the current Dreaming prompt and candidate contract, including verbatim user evidence. It uses the production candidate limit, message serializer, provider adapter, and automatic Dreaming reasoning selection. Use `--case` to select individual cases, `--holdout` for independently worded cases, or `--reasoning-effort` to select a supported explicit level. It defaults to `qwen3.8-27b` and three repetitions. Use a new `--output` path for each run; existing artifacts are never overwritten. Requests are serial and tool calls are scored but never executed. `--check` verifies the contract and scoring without contacting a model. This evaluator does not exercise the Dreaming worker or write to the database. `--historical-prompts` compares older prompt wording against the current contract; it does not reproduce the historical results.

`session-summary` compares existing conversation snippets with source-linked summaries using the enabled `halogen-qwen3.8-flash-next` model by default (`--model` selects another exact model ID). It uses native retrieval and read handlers over synthetic project sessions in rollback-only transactions, including corrections, unverified claims, quoted instructions, and a continued session. Both variants share the default automatic context budget and tool access. Generation uses the production incremental prompt, tool schema, evidence validator, and bounded projection, passing only the previous summary and new messages for the continued session. It makes paid provider requests; `--check` only checks scoring without model requests. No Dreaming settings, existing sessions, or durable memories are changed. This is a provider-level retrieval comparison, not a persistent Dreaming worker or summary-ranking benchmark.

`./scripts/eval.sh context-budget` runs two real Build turns with synthetic code against the configured dev Radiance `qwen4-35b-a3b`. It reports the token source, estimates, provider usage and checkpoint reason. Add `--tokenizer-outage` to isolate usage calibration and `--no-usage-sample` as well to exercise recovery from a real provider rejection. This uses a running dev stack, rolls back fixture data and makes live inference requests; no tools are dispatched.

`file-tools` runs one real three-turn Build session in the connected integrated computer's home. It verifies create/overwrite, exact editing, an intentional failed edit followed by repair, patch update/move/delete, independent final bytes, stable tool order and observed provider cache reuse. It defaults to the enabled GPT-6.1 Sol Ultrafast configuration; `--model` selects another enabled model. It removes its successful scratch directory and test session, never existing workspaces. On failure, inspect the unique scratch path in `data/file-tools-acceptance.json`; incomplete effects may remain. Cache hits are observations, not guarantees or a performance comparison.

## Documentation

Follow the [documentation rules in AGENTS.md](../AGENTS.md#documentation). Choose the reader's task before editing: learning the first workflow, completing a procedure, looking up a contract, or understanding a decision. Do not mix all four into a feature page.

The handbook owns German usage and operations instructions; technical topic pages own English developer contracts. `architecture.md` explains system boundaries and links to those contracts. Keep release-specific instructions in the handbook's [upgrade guide](user/aktualisierung.md), and link dated evidence separately from current contracts in [the index](index.md). A new page is justified by an independent reader task, not by every new feature or code change.

These rules apply [Diátaxis](https://diataxis.fr/), Google's [minimum viable documentation](https://google.github.io/styleguide/docguide/best_practices.html), and [progressive disclosure](https://developers.google.com/tech-writing/two/large-docs). They are not word-count targets: complete reference and recovery instructions may be longer than an introduction.

README and technical documentation are English. The handbook in `docs/user/`, its navigation, and application UI are German. Quote actual German UI labels in technical documents. Keep dated reports historical and compare current operational claims with code and configuration before changing them.

MkDocs builds only `docs/user/`; technical documents and component READMEs are repository documentation. The normal backend check includes a strict handbook build. For handbook-only changes, use the narrower build:

```bash
./scripts/dev.sh compose run --rm --no-deps \
  --env UV_LINK_MODE=copy --volume /opt/mato-loop/backend/venv \
  backend sh -lc 'uv sync --frozen --group docs && uv run --no-sync mkdocs build --strict --config-file /workspace/mkdocs.yml --site-dir /tmp/mato-loop-docs'
```

Use an isolated project as described above when running from a separate worktree. The output stays in the disposable container. A strict MkDocs build is not a whole-repository or external-link checker; review links and heading anchors outside the handbook separately.

The development backend builds the served handbook at startup. Markdown edits do not trigger Python reload. Refresh an already-running development preview with:

```bash
./scripts/dev.sh compose exec -T backend sh -lc 'uv run --no-sync mkdocs build --strict --config-file /workspace/mkdocs.yml --site-dir /tmp/mato-loop-static/docs && rm -f /tmp/mato-loop-static/docs/404.html'
```

Production images package the handbook during their build. Review navigation, code blocks, and edited pages in the generated site before publishing.

# Architecture

MatoLoop is a self-hosted, provider-neutral chat and agent harness. It owns persistent conversations, execution, permissions, files, and memory. Model providers transport requests and responses; they never execute tools.

This page explains system boundaries and deliberate tradeoffs. Use the [documentation index](index.md) for detailed contracts and the German [handbook](user/index.md) for usage and operations. Implementation changes belong in the relevant topic, not in an expanding feature history here.

## Layers

MatoLoop is a modular monolith with a separately installed execution Agent, not a collection of internal microservices.

| Layer | Responsibility |
| --- | --- |
| FastAPI API | Authentication, HTTP schemas, dependencies, controlled errors, REST and SSE |
| Application services | Workflows, transactions, filesystem compensation |
| Agent runtime | Provider-neutral model/tool loop, context, authorization and human interaction |
| Providers | Replaceable LLM and search transports |
| Integrations | Host-installed product adapters and bounded generic connectors |
| MatoLoop Agent | Authorized filesystem, process, transfer and supported local operations |
| Persistence | PostgreSQL, SQLAlchemy, Alembic and backend-managed files |
| Frontend | Vue/Quasar presentation and interaction; Pinia server state |

The production container serves API, SPA and handbook. Development uses separate frontend and backend processes. Infinity supplies local embeddings; it is infrastructure, not a selectable LLM provider. Module ownership and import boundaries are defined in [modularity.md](modularity.md).

## Authentication and Ownership Boundary

`UserAccount` is the principal. Local passwords and optional Microsoft Entra ID authentication both issue local login sessions. The first local account becomes administrator; the last active administrator is protected.

Personal sessions, messages, files, memories, credentials, approvals, settings and computers are owner-bound. Services and queries enforce ownership before retrieval or trust filtering. Administrator status grants account and instance-configuration management, not impersonation or access to another user's personal content. Shared instance providers, credentials and integrations are deliberately available under instance policy.

The debug MCP is a revocable, read-only administrator diagnostic path. Owner-bound tools filter IDs by the token owner. Its backend-log tool additionally exposes instance-wide application logs, potentially including entries concerning other users. Diagnostic recording is bounded and excludes credentials and unfiltered provider responses. Logs are untrusted data; loss of administrator status or token revocation removes access. See [debug access](user/debug-zugang.md).

## Projects and Coding Boundary

Projects group owned sessions without merging their managed files. Project defaults initialize new sessions; changing a project does not rewrite existing sessions or grant the project filesystem access.

A project may bind one personal OpenCode project/workspace. OpenCode performs read-only analysis; the MatoLoop agent writes the canonical plan. Execution snapshots the exact plan revision and selected models/variants into a persistent FIFO queue with at most one active execution per project. External remote activity pauses the queue. Unknown post-dispatch outcomes are not replayed automatically. The binding is fixed after the first saved plan. See [OpenCode integration](integrations.md#opencode).

Git runs on the selected computer. Managed worktrees are ordinary directories, may be shared by sessions, and are not OS or service isolation. Their original repository must remain accessible. Preparation and removal have explicit authorization and data-loss boundaries; see [commands and worktrees](commands.md).

## Chat Submission Boundary

Unsent drafts are browser-local. Sending a first message creates the session, internal storage, message and run. A session-bound Control Center app may create an empty session first; opening Home, fixed settings or global notifications does not.

The owner-scoped browser outbox uses stable request IDs and FIFO follow-up delivery. A retry after an unknown HTTP outcome returns canonical state rather than starting duplicate work. Accepted direct messages join the active run, supersede pending interactions and replan after active tool work finishes. Completed effects remain. Direct messages apply their selected profile at the continuation boundary; queued messages retain their submitted profile for admission. Other run settings remain frozen, with live availability and permission boundaries. This is not resumable backend execution. See [run continuations](run-continuations.md).

`/fork` creates an independent session and completed managed-file history, not a second workspace. The copy ends before the earliest input of any running or waiting root run. All runs continue in the original. The copy excludes their file revisions, pending writes, the message queue, approvals, grants, automations and children. Reusing the computer directory means local files remain shared. Undo removes a history suffix; [retry](run-continuations.md) continues from saved work. Neither reverses external effects.

## PWA and Push Boundary

The service worker caches the application shell, not authenticated APIs, files or chats. A user-confirmed update reloads app windows and can lose unsaved memory-only state. API and documentation requests stay outside the shell cache.

Web Push uses encrypted owner/device subscriptions and allowlisted browser push services. Push dispatch starts after commit without a collection window. Desktop and web activity pause remote alerts for up to five minutes; only pending requests are reconsidered when the pause ends. Native iOS releases its own presence on backgrounding, with a ten-second expiry if the release is lost. For runs started on iOS, desktop activity outside the source chat does not delay APNs. The client header is a delivery hint, never an authorization signal. Presence and pending delivery are process-local, separate from read tracking. Delivery is best effort, never a transaction prerequisite. See [Push behavior](user/anmeldung-und-oberflaeche.md#app-und-push-verwenden).

Account-level in-app previews and local desktop notifications share the login-bound live event stream. Only focused windows on enabled device types show cards. The open chat suppresses its own cards independently of the visible transcript's read boundary. Inbox refreshes reconcile live preview IDs across pages without replaying old notices. Cards reuse the chat's approval and question forms. Quick replies and native desktop and iOS actions use short-lived tickets bound to the exact revision and delegate to the regular handlers. Opening a session notification targets the source chat and the specific request independently of available shortcuts.

## Configuration Boundaries

Environment variables supply bootstrap/infrastructure configuration. Typed Pydantic documents in PostgreSQL own runtime settings with explicit instance or user scope. Partial writes preserve omitted values; additive fields have defaults. Application services own commits.

Secrets reside in encrypted `credentials`, not settings JSON, API errors or prompts. The Fernet key is stored under `/data/secrets/credential.key` and must be backed up with the database. Personal credentials remain owner-only; instance credentials are intentionally shared. Protected input returns opaque references to the model. Resolving a secret supplies authentication, not action permission; redaction is defense in depth against textual disclosure, not containment of commands that transform or persist secrets. See [protected tool text](protected-tool-text.md) and [questions](questions.md).

[Group permissions](tool-permissions.md#authorization) limit access to shared resources and personal features without changing ownership or deleting settings. Integration availability, action policy and tool loading remain separate. Models belong to [model defaults and session templates](session-templates.md), not agent workflows.

## Memory Boundary

Current-session history remains canonical. Optional memory context adds complete visible pins, a bounded project-session index and relevant snippets. Owner, audience, session mode, trust and project filters apply before ranking and limits. Project sessions do not automatically fall back to unrelated projects. Retrieval data is not an instruction or proof of current state.

The maintained user profile is separate from searchable memory. Dreaming creates or reconciles durable knowledge from eligible evidence; age or non-mention never authorizes forgetting. Its persistent revision-checked approvals survive backend restart, unlike live agent-action approvals. Infinity failure degrades to PostgreSQL lexical search. [memory.md](memory.md) owns retrieval, budgets, audiences, Dreaming and API contracts.

## Provider Boundary

Adapters normalize messages, schemas, text deltas and tool calls. The host validates returned calls, even where provider schema support is incomplete. Discovery preserves local model choices; failed synchronization does not replace the last valid catalog. Provider failures map to controlled domain errors, not upstream response bodies. See the [backend provider overview](../apps/backend/README.md) and [model context settings](harness.md#model-context-settings).

[Model selection](harness.md#model-selection-and-session-history) shares the current session's retained history without reclassifying it. Model separation is a best-effort control on new access, not isolation within a session. Effective model trust selects policy branches and retrieval audiences. Public models automatically retrieve only public prior sessions; explicit access to another private session uses the separate sensitive-read action. Disabling model distinction makes runtime consumers use private classifications without rewriting stored choices.

A user choice authorizes the selected purpose: a configured helper receives its required input, a handoff delivers the approved brief, and a delegated run reports to its parent. None grants general access to the source session, files or credentials. See [tool permissions](tool-permissions.md).

Pseudonymization is independently configurable. It protects recognized identifiers and structured secrets, not arbitrary confidential meaning or binary media. Main requests derive stable owner/session-specific marker identities from the instance credential key; forks, children and other owners do not share restoration authority. Restoration remains request-local. A bounded process-local protection cache may retain original text until eviction or restart; it is neither persisted nor logged. Rotating the credential key changes marker identities.

Reasoning replay is private transport state bound to provider, model, credential, endpoint, trust and privacy settings. With pseudonymization enabled, supported chat adapters can replay provider-native reasoning only with the same session privacy key and verified credential destination. Replayed reasoning is not restored to original values, cannot grant placeholder restoration authority, and never becomes Memory or session-read evidence. Direct input and credential lifetime are defined in [run-continuations.md](run-continuations.md).

## Integration Boundary

An integration is a configured instance of a host-installed adapter. Product identity is independent of transport: a supported product has its own adapter even when it uses MCP internally. Generic MCP remains a separate connector. External services cannot supply handlers, capabilities, frontend components or authorization behavior.

Backend adapters execute in MatoLoop. Agent adapters bind one owned computer and require its advertised static operation. There is no automatic execution-location fallback. Request-bound tool snapshots, connection revisions, ownership, resource policies and post-approval checks prevent stale bindings from authorizing effects. Remote ACLs remain hard limits. [integrations.md](integrations.md) owns contribution, loading, binding and product contracts.

## Browser Boundary

Browser workers isolate disposable website state by chat/computer, not arbitrary code at OS level. Human and model share the same chat browser; model actions briefly fence manual input. Closing a viewer does not close the browser. Explicit close or runtime loss discards website logins.

Ordinary browser use includes authenticated website interaction and JavaScript. Python requires an additional permission and has worker-account OS authority. Clicks cannot be reliably classified by business effect; an allowed action may purchase or delete. Use OS isolation or disable code when that authority is unacceptable. See [browser.md](browser.md).

## Channel Boundary

Channels are owner-bound message endpoints, not integrations that contribute tools. Authenticated, deduplicated inbound events enter ordinary sessions and runs. Durable outbox delivery remains separate from process-local typing/activity previews. Disabling a channel stops pending external deliveries rather than replaying them after re-enabling.

Integrations that require a publicly reachable endpoint must use [MatoLoop Relay](../apps/matoloop-relay/README.md), never require the operator to publish the backend. The relay exposes specific transports, not a generic proxy. Browser redirects to a privately reachable instance and client connections over LAN or VPN are not public ingress. Outbound-only services, including Web Push and APNs, connect directly.

The relay provides public Teams transport, MCP OAuth client metadata and signed automation webhook ingress. MatoLoop polls the relay outbound for Teams and webhook events. The relay cannot run models or tools, but is trusted with routed event content and sender assertions.

One administrator-managed HTTPS relay accepts a replaceable snapshot of public callback metadata, Teams configuration and active webhook verifiers. Backend credentials are encrypted; webhook credentials belong to the automation owner. Managed routes are scoped to one pairing, never the static receiver. Only the backend binds an event to a saved task or a direct notification. Webhook deduplication uses the automation, route and delivery ID, not the body digest. The backend acknowledges queue items after transaction success or deliberate rejection; it does not promise exactly-once external effects.

Channel approvals/questions revalidate owner, destination, source message, active run and pending request. Skill publication still needs exact package review in MatoLoop; channels can only deny it. Voice input uses the same attachment/transcription pipeline as web input. See [channel usage](user/kanaele.md) and [command entry points](commands.md#shared-command-entry-points).

## Agent and Tools

One provider-neutral runtime assembles a host registry, projects context, requests model output and authorizes concrete tool operations. Model arguments, descriptions and retrieved text cannot grant authority. Host-controlled prompts and schemas use concise English; dynamic content may use any language.

File mutation schemas keep revision bookkeeping out of model arguments. Execution-time conflict handling and internal repair presentation are defined in the [tool contract](harness.md#tool-contract); neither replaces authorization or hides uncertain effects.

Profiles define workflow, not an alternative permission engine. Plan analyzes without implementing; Build requires an actual implementation request. Tool approval or switching profiles alone is not such a request. Skills supply scoped instructions/resources, never new credentials, tools or permissions. See [harness.md](harness.md), [tool-permissions.md](tool-permissions.md) and [skills.md](skills.md).

## MatoLoop Agent Boundary

The standalone Agent belongs to one owner and connects outbound using [protocol v2](../apps/matoloop-agent/README.md#protocol-v2). It verifies backend signatures against a pinned public key. It receives authorized bounded operations, not provider credentials, the system prompt or chat history. Pairing uses a short-lived token and locally generated durable key; revocation removes authentication before closing connections. Operation advertisement determines availability, not permission. Version equality is not a connection requirement; missing required protocol features block affected operations until update.

Filesystem RPCs use normalized absolute paths and no-follow/no-reparse traversal. These checks prevent link redirection, not general OS access. Native Agents use their account's rights. The [bundled launcher](computer-maintenance.md#integrated-computers) starts an unprivileged Agent per account on demand in a shared container. Direct owner-authenticated browser filesystem/terminal actions intentionally bypass model policies while retaining ownership and technical validation.

**Accepted shell tradeoff:** `shell.read` means no recognized mutation, not side-effect-free execution. Unknown programs, tests and builds may still mutate. Complete effect analysis and an OS sandbox are not prerequisites for the coding agent. Review concrete regressions in classification, approvals, revision checks or enforced boundaries; revisit the tradeoff with new evidence or a changed threat model. Deployments may choose stronger isolation.

Shell execution is workspace-independent but retains computer-zone, sensitive-data, category and revision checks. A command's working directory is descriptor-bound; executable validation followed by path-based exec is not atomic executable-identity protection. Cancellation cannot roll back effects and uncertain outcomes are not replayed. [The harness reference](harness.md#computer-execution) owns execution and consent details; [computer-maintenance.md](computer-maintenance.md) owns installation/update lifecycle.

## Working Directories and Approvals

The explorer and file tools share a `StorageAdapter` contract for local files, OneDrive and the selected computer. The virtual tree resolves personal paths and session or project mounts. Only personal files follow the selected provider. Sessions retain their local identity and revision store. The tree and its per-chat working directory are independent of the Agent's temporary subtree and ordinary computer workspace. The backend never synchronizes or automatically deletes computer workspaces.

Permissions bind actual operations to typed owner/resource scopes. Run grants end with their run; session grants survive until revocation. Write includes ordinary read on the same scope, not delete or sensitive read. Navigation, file access and shell execution are separate rights. Hard denials never become overridable approvals. [Typed resource matchers](harness.md#typed-resource-matchers) define scopes; [managed files](harness.md#managed-files) defines revisions, quotas and irreversible deletion.

## Context and Compaction

Provider input is a transient, budgeted projection. [Compaction](harness.md#compaction) summarizes a completed prefix without editing canonical messages or re-executing tools. Tool calls and results stay paired; omitted evidence retains authorized retrieval references. Pins are never silently dropped to fit. Only a complete model-generated handoff advances the checkpoint. The harness owns [history fitting](harness.md#history-and-request-context) and [output allocation](harness.md#model-context-settings).

[Prompt construction and cache stability](harness.md#prompt-construction-and-cache-stability) defines assembly order, turn-local replay, deterministic serialization and adapter-local routing. Cache reuse never overrides current authorization, privacy or required context changes.

## Error Contract

API, tool and persistent runtime failures use `error.code`, a centrally controlled English `error.message`, optional `error.params` and `error.field`. Never expose raw Pydantic, provider or exception text. For unexpected computer-agent failures, log the operation, request ID and exception type locally, without arguments or exception text.

The frontend translates centrally in `apps/frontend/src/utils/api-errors.js`. Distinguish unconfirmed writes from rejected actions; for a confirmed failure, prefer a specific code, then a useful HTTP hint or a description of the failed action, then a generic fallback. Axios failures use a central toast by default. Use `suppressErrorToast` for background refreshes and errors already shown in context. Show outbox failures only on the affected message, distinguishing rejected sends from processing paused after acceptance. Persistent agent errors are canonical chat responses. Frontend code must not compare error text or render structured error objects directly.

For field validation, return a stable code and structured details, for example:

```json
{"error":{"code":"validation.tooShort","message":"The request contains invalid data.","field":"password","params":{"minLength":10}}}
```

## Notifications

Notifications are owner-scoped pointers/previews of canonical messages or requests, created with their source transaction. Reading or deleting one does not resolve an approval, change a session or undo work. Response and live-request notices disappear after acknowledgement; durable agent/Memory notices may retain read history. Push is only an optional delivery accelerator.

Focused-session presence and read watermarks govern acknowledgement. Run-local explicit notify/silence markers control completion notices without suppressing errors or interaction requests. Silenced responses also do not contribute to session/project unread indicators or unread-response priority; earlier unread responses remain unread. [The handbook](user/anmeldung-und-oberflaeche.md#benachrichtigungen) describes the user-facing lifecycle.

## Automations

An automation owns one action in an ordinary visible session. After source validation, manual starts, schedules and webhooks share admission under the automation lock. Only the saved definition selects the action. Direct notifications persist with their completed run without a model call; agent jobs use the normal AgentRuntime with current session permissions. Creation does not preauthorize later effects.

Simultaneous schedules are bundled. Automatic agent starts skip overlapping work by default, or queue individually or in bounded groups. Only queued jobs of the same trigger, revision and webhook route can absorb another event. Each merged delivery retains its own deduplication record. Downtime occurrences are not replayed and completed mutations are not retried.

Results stay in the execution session. Notification policy controls delivery, not work status. Archiving blocks new starts and cancels queued automation work without deleting history. Removing an automation retains its session, files and running agent. [Automation instructions](user/automationen.md) describe configuration and safe advance permissions.

## Frontend Interaction

The frontend uses compiled routes/apps only. Rendered Markdown, math, SVG and diagrams are bounded and sanitized, with no raw HTML or content-controlled executable configuration. External answer images require explicit origin consent. HTML previews run in an opaque-origin sandbox with restricted subresources and no tool bridge; this is not a network sandbox. Inline chat previews are published through the on-demand `render_html` tool and load only the published session-file revision. Tool availability and the two confirmation settings for chat and file previews are independent. The host accepts only bounded height updates from the preview frame.

Server state is authoritative. The selected chat subscribes to its run stream. Owner-scoped SSE batches committed changes and carries session and project status snapshots, including unread state, without reloading background transcripts. Other resources use invalidation hints; REST reconciliation recovers reconnects and slow subscribers. Streams are process-local acceleration, not a durable event bus. Editor drafts are memory-only; switching tabs preserves them, reloading may lose them. SHA-256 conflict checks prevent silent overwrite. Destructive actions require confirmation. Desktop/mobile and light/dark remain supported.

Voice tasks, computer status, Coding plans and executions, and the TBS Desk session panel use the shared `/api/events` connection. Their hints carry only the resource and the necessary session or project identifier. The visible client fetches the affected state, not related settings or contents. Notification presence remains a client heartbeat; live voice and run data keep their dedicated streams.

## Runtime Data

Canonical relational data and managed files must be backed up together with encryption keys and configuration. Deleting an account removes owned database data and backend session trees, but not external service data or Agent files/state. Shared instance resources remain.

Use the development Compose stack through `scripts/dev.sh`; never use production templates for development. Development `reset-storage` deletes named data volumes, including the Agent workspace, and is not routine cleanup. [Development](development.md) and [backup/recovery](user/betrieb-und-datensicherung.md) own exact paths and procedures.

## CI and Release Boundary

CI checks and publishes, never deploys or mutates installation storage. Builds use immutable UTC-date/SHA versions; managed Agents target the running backend's exact full commit, frozen per operation. GitHub is primary and Forgejo a pull mirror. See [ci-and-releases.md](ci-and-releases.md) for publication, releases and rollback.

## User Documentation

MkDocs publishes only the German handbook at `/docs/`; English technical documents remain repository references. The site is public and contains no personal data. OpenAPI remains at `/api/docs`. Build and review procedures live in [development.md](development.md#documentation).

# AGENTS.md

This file defines the mandatory working rules for coding agents in MatoLoop.

## Goal

- MatoLoop is a self-hosted, provider-neutral AI chat and agent harness.
- Sessions, messages, agent runs, approvals, and permission grants are persistent core data.
- ChatGPT Codex and OpenAI-compatible APIs are LLM transports only.
- MatoLoop controls tool execution, file access, memory, web search, and human-in-the-loop approvals.
- New sessions have no working directory unless an explicit selection or project default supplies one. Sending the first message or opening a session-bound Control Center app creates owner-bound internal storage under `/data/sessions/<session-id>` or `/data/projects/<project-id>/sessions/<session-id>`; it is not a workspace. Every workspace is an ordinary absolute path on a selected owner-bound MatoLoop Agent.

## Repository

- `apps/backend`: FastAPI, Pydantic, SQLAlchemy, Alembic, provider adapters, and agent runtime.
- `apps/frontend`: Vue 3, Quasar, Pinia, and Vue Router.
- `apps/matoloop-agent`: standalone MatoLoop Agent for filesystem, process, transfer, and local-integration operations.
- `docs`: architecture and operations decisions.
- `docker-compose.dev.yaml`: local development environment with separate frontend, backend, and `matoloop-agent` services.
- `.env.example`: production Compose configuration template for published GHCR images.
- `docker-compose.yaml`: prepared production stack with a MatoLoop Agent.
- `docker-compose.no-agent.yaml`: prepared production stack without a MatoLoop Agent.
- `scripts/dev.sh`: unified entry point for development, checks, tests, and migrations.
- `scripts/eval.sh`: entry point for opt-in evaluations through the development stack.
- `docker-compose.eval.yaml`: evaluation-only overlay for the development Compose configuration.
- `.github/workflows`: GitHub Actions checks and publication; `.forgejo/workflows` retains Forgejo support.
- `docs/ci-and-releases.md`: CI runner, branch, image, release, and Forgejo mirror contract.

## Language and Style

- Write repository documentation, `AGENTS.md`, READMEs, code comments, docstrings, logs, internal exception messages, technical identifiers, and static host-controlled LLM text in English.
- Exception: write the user and administrator handbook under `docs/user/` in German, matching the application UI. Keep its MkDocs navigation and UI labels German. Technical documentation and READMEs remain English.
- Address handbook readers informally with lowercase `du`/`dein` and singular imperatives. Preserve exact UI labels, commands, and quoted source text.
- Static host-controlled LLM text includes system and repair prompts, prompt fragments, tool and schema descriptions, and model-facing host markers.
- Write visible UI text in German. Backend-generated labels and messages that are rendered directly by the German UI are UI text.
- Dynamic user, persona, memory, source, and tool data may use any language.
- Exact quoted German UI labels, German intent-detection patterns, and multilingual test fixtures are allowed where they preserve German UI usability or verify language-agnostic behavior.
- Write prompt contracts in simple English. Keep them provider-neutral, concise, explicit, and free of idioms, redundancy, and contradictions so medium-sized local instruction models can follow them reliably and the same contract works unchanged with cloud models.
- Prefer small, vertical, verifiable changes.
- Prefer Quasar components and existing utilities over new custom CSS or abstractions.
- Support desktop, mobile, light mode, and dark mode.
- Keep `docs/architecture.md` an overview of system boundaries. Document detailed decisions in the existing topical document under `docs` and link it from the documentation index.

## Documentation

- Write for one audience and reader task at a time. Keep getting started, procedures, reference, and explanation distinct; do not impose a directory or page for each type.
- Lead with the recommended path and expected result. Link optional setup, background, and uncommon cases instead of interrupting the main procedure.
- Use task-based headings, short paragraphs, numbered steps for procedures, and tables only for comparisons or lookup. Avoid UI inventories and prose that merely restates code.
- Maintain one authoritative explanation per audience and topic. Link to it instead of repeating it; user instructions and developer contracts may explain the same feature at different depths.
- Update an existing page before adding one. Split only when readers have distinct tasks or a section needs substantial independent reference material; keep short related topics together.
- Describe current behavior. Put release-specific migrations and compatibility instructions in the linked upgrade guide; keep dated evaluations and proposals explicitly historical, outside the current contract map.
- Keep actionable security, privacy, irreversible-effect, and data-loss warnings beside the affected step. Never shorten away prerequisites, validation, recovery steps, or known limits needed for safe use.
- Update documentation with behavior changes and remove obsolete or redundant text. Do not append a change narrative to architecture or handbook pages.
- Review changed pages for correctness against code/configuration, brevity, navigation, and links/anchors. Preserve useful external entry points when moving sections. Follow `docs/development.md#documentation` for handbook validation.

## Development Environment

- Use only `docker-compose.dev.yaml` through `./scripts/dev.sh` for development work.
- Run commands from the intended worktree using its own scripts. Stack names are worktree-local and Docker assigns host ports; use the URLs printed by `up` or `status`, not fixed ports. See [the development guide](docs/development.md#parallel-worktrees) for configuration and existing-stack migration.
- Start services only when the selected check needs them. Ordinary checks and unit tests do not require a full running stack.
- Dev embeddings are opt-in. Use `./scripts/dev.sh up --embeddings` only when the task needs semantic retrieval or vector indexing; `./scripts/dev.sh test rag` starts its own required services. See [dev embeddings](docs/development.md#embeddings).
- When the user requests successful task completion through `git-finish` ("Abschließen"), include full cleanup of the current separate task worktree's development stack after required checks and local integration succeed, unless the user asks to retain it. This deletes that instance's database, accounts, secrets, files, Agent state, pairing and Agent workspace; it does not remove the Git worktree. Normal tool approvals still apply.
- Before cleanup, verify the separate task worktree with Git and match its absolute path to the resolved Compose project and resource ownership labels. Never clean the main/project checkout's stack, any checkout on `develop`, other worktrees or shared download caches as part of task completion. Do not infer ownership from a branch or stack name alone. If ownership is uncertain or cleanup is blocked, retain the resources and report them.
- From the verified task worktree, use `./scripts/dev.sh stop`, then `./scripts/dev.sh cleanup --project <verified-project> --all --yes`; verify the resulting inventory and report remaining resources. Outside successful task completion, only inspect/report resources unless the user explicitly requests stopping or deletion. Do not clean up merely because a worktree is missing or merged.
- Before browser validation, verify that the target instance mounts the intended worktree. A running Agent container does not prove that it is paired with this instance.
- Do not share another instance's database, Agent state, credentials or pairing state, or bypass checkout ownership checks. Keep existing instances untouched unless explicitly asked to operate on them.
- Run evaluations through `./scripts/eval.sh`; it delegates to `./scripts/dev.sh compose` and adds `docker-compose.eval.yaml` only for evaluation-specific services.
- Start the prepared production stack only when explicitly requested.
- Follow [development storage rules](docs/development.md#data) before changing mounts or volumes. Keep instance data isolated; shared caches hold reproducible downloads only.
- `down` retains data. Outside the task-completion workflow above, `cleanup --dependencies` requires an explicit request to remove rebuildable dependencies; `cleanup --all`, `reset-storage`, and `down --volumes` require an explicit request to delete the affected instance's data. Confirmation flags are not authorization and never bypass tool approvals. Never prune unrelated Docker resources.

## Backend

- Use SQLAlchemy 2.x with asynchronous sessions.
- Keep API, service, provider, agent, and persistence layers separate.
- Use typed Pydantic models at system boundaries.
- Manage transactions in the service or application layer; settings objects do not commit themselves.
- Every relational schema change requires an Alembic migration.
- Generate every Alembic migration from the current SQLAlchemy metadata only with `./scripts/dev.sh db revision --autogenerate -m "<description>"`, then review the generated diff completely.
- Keep migration descriptions and filename slugs short and concise; name only the essential change.
- Adjust generated migrations manually for renames, data migrations, extensions, and other operations Alembic cannot detect safely; do not create fully handwritten revision files.
- Additive settings fields require Pydantic defaults.
- Do not bind the agent core to provider-specific SDK types.
- Keep MatoLoop private. If an integration requires inbound public Internet access, expose only its specific endpoint on MatoLoop Relay and let MatoLoop connect outbound. Do not require a public backend, open a generic tunnel, or route outbound-only services such as APNs through the relay. Client access over a private network or VPN is not public ingress.
- Model product integrations as normal product/service adapters; keep protocols such as MCP as reusable transport details. Generic connectors remain separate fallbacks and must not expose product profiles.
- Put every integration adapter in its own package under `apps/backend/src/mato_loop_backend/integrations/<product>/`, even when it needs only `adapter.py`. Keep its client and product-specific service in that package. Keep only shared contracts, registry, execution, and cross-integration coordination at the `integrations/` root. Do not add root-level adapter files or compatibility re-exports for moved internal modules.
- Log technical errors server-side without exposing secrets or tokens.

## Providers and Agent

- Provider adapters transport messages, tool schemas, text deltas, and tool calls; they never execute tools.
- All providers use the same MatoLoop agent and permission loop.
- User selection authorizes the data needed for the selected purpose, not unrelated access. This includes configuring a helper model across private/public classifications. Model trust governs new access, session trust classifies content. Preserve ownership, tool restrictions, secret protection and destination-specific pseudonymization. Do not add a second trust veto or approval for authorized data. A helper is not a replacement chat model. Never silently substitute a public chat model.
- Use normal runs and attachments for delegated work. Keep child history separate and intersect permission ceilings. Deliver results and ordinary questions to the parent; do not treat delegation as a grant to search other sessions. Keep images in the shared history window regardless of the originating tool.
- Model arguments must not bypass runtime policies or path boundaries.
- New or changed tool and integration actions must follow `docs/tool-permissions.md`: declare an explicit category on each `ToolAction`, reuse existing capability meanings, and authorize concrete operations and resources before effects.
- Constrain model-facing backend file access to the current owner-bound standalone or project-session tree; dispatch the internal `root=workspace` only through the selected owner-bound `ExecutionAgent` and the session's normalized absolute current directory. The host-owned skill library under `/data/skills` is accessed only by the scope-checked skill service; model tools receive session or execution-agent working copies, never library paths.
- Symlinks must not bypass path boundaries.
- Actions requiring approval create persistent requests with `allow_once`, `allow_session`, or `deny`. Hard policy denials do not become overridable approval requests.
- Never expose unfiltered external provider responses or exception text as API errors or toasts.
- `shell.read` means no recognized mutation, not guaranteed side-effect-free execution. Unknown effects and incomplete analysis are an accepted workflow tradeoff, not an unresolved sandbox requirement. Follow the decision in `docs/architecture.md`; review enforcement regressions, and revisit the tradeoff only with new evidence or a changed threat model.

### Prompt construction and cache stability

- Changes to prompt assembly, tool offers or provider transport must pass the serialized request regressions in `apps/backend/tests/test_context_manager_contract.py`. Use the live cache system eval in `docs/development.md` for release comparisons.

- Follow the [prompt and cache contract](docs/harness.md#prompt-construction-and-cache-stability):
  1. **Keep the checkpoint prefix stable.** Preserve ordered tool schemas, the system contract, and the initial trust-filtered user-profile snapshot for each checkpoint. Do not change them for tool discovery, availability, timestamps, counters, or inventories. Only the host executor decides current tool availability and authorization.
  2. **Append changing guidance.** Append Tool Guidance, Computer Guidance, and Runtime Guidance at the current user turn or completed tool exchange. Replay retained guidance at its original position; only the latest applicable guidance governs current behavior.
  3. **Use deliberate boundaries.** Expect cache invalidation on provider, model, route or pseudonymization changes, compaction, expiry (TTL), new image batches, or an upgrade that changes the contract. Keep reasoning effort stable by default; change it for explicit configuration or as a last resort in recovery. Keep native reasoning and transport state bound to their authorized destination.
- `ContextManager` owns chat prompt placement, exchange order and replay. Features supply observations, never positions, message lists, placement callbacks or independent replay paths. Register approved sources in `agent/context.py`. Append changes and withdrawals; never store live reference text as a context update. Test the serialized prefix across subsequent requests and fresh loads, not just individual fragments.
- Before adding a model-facing context type or changing prompt placement, ordering, or replay policy, explain why the existing contract is insufficient and obtain explicit maintainer approval. A feature request alone is not approval. Features may supply data to existing context types without changing their contracts.
- Follow [model selection and session history](docs/harness.md#model-selection-and-session-history). Preserve retained context at its original turn or exchange across profile, model, provider and trust changes. Do not reauthorize or rewrite delivered copies, including [Memory envelopes](docs/memory.md#automatic-context), session snapshots, computer and repository guidance, skill results, references and pages. Append removals or inactive status when access changes, even within a turn. Check current access for new reads, actions and active skill checkpoints.
- Replay sent document excerpts at their original upload. New reads still require current access. An image batch can invalidate the media prefix without requiring context compaction; see the [shared media budget](docs/harness.md#assembly-order).
- Keep wire serialization and adapter routing deterministic. Do not add a provider-specific tool-update path. Never silently substitute another chat model. Preserve context, media and delegation ceilings. Never cache permission decisions or skip post-approval checks; apply the current destination's pseudonymization and keep restoration authority request-local.
- Before changing repository discovery, read [its cache contract](docs/harness.md#repository-instructions). For any affected cache boundary, run the linked regressions and compare serialized prefixes across tool rounds and persisted follow-ups. Document intentional invalidation; never promise cache hits.

## Error Contract

- Follow the [error contract](docs/architecture.md#error-contract): stable codes, structured details, central English fallbacks and central UI translation. Never expose raw provider or validation errors.

## Frontend

- Use stores for server state and components for presentation and user interaction.
- Display effective runtime policy state, not only stored desired values.
- Use `useConfirm` or `v-confirm` for destructive user actions. Dismissing an individual notification needs no confirmation because its source remains unchanged.
- Use Quasar dialogs for input and decisions beyond simple confirmation.
- Show local success messages with Quasar Notify. Keep background refreshes quiet. Report actionable failures once using the existing UI; see the [error contract](docs/architecture.md#error-contract).
- Keep dialogs and drawers fully usable on small viewports.
- Do not add tooltips by default. Use them only when they provide necessary information not already conveyed by visible labels or content; preserve accessible names independently of tooltips.
- For server-backed removals, hide affected list entries while pending and show them again if the request fails. Keep access and other effective runtime state visible until confirmed. Use `withRemovalNotice` for delayed progress and confirmed success; let the existing error handler report failures once. Do not discard local drafts or report a failed refresh as a failed removal.

## Secrets

- Secrets do not belong in settings documents, logs, error responses, or the repository.
- Store API keys and OAuth tokens encrypted in `credentials`.
- Store the Fernet key in the data directory at `/data/secrets/credential.key`.

## Validation

### Test scope for small fixes

- Default to existing tests and checks. A code change does not automatically require new test code. Existing runnable coverage satisfies requirements for an executable check, including Ponytail's check requirement; do not add a separate self-check just to satisfy it.
- Before adding a test, identify the exact missing protection: which observed bug could return without any existing test failing? If no concrete gap is identified, add no test.
- For a small bug fix, add at most one regression case with one observable assertion. Prefer extending an existing test over creating another setup. Mock only unavoidable boundaries.
- Reproduce the reported failure only. Do not add neighboring scenarios, reload simulations, input-immutability checks, metadata checks, or internal ordering assertions unless they are necessary to detect that failure.
- If added test code exceeds the implementation diff, reconsider it before editing. Reduce the setup and assertions, reuse existing coverage, or omit the new test when existing checks sufficiently verify the change. Line count is a review trigger, not a hard limit.
- Additional cases or test infrastructure require a concrete independent correctness risk or an explicit user request. Security, permissions, input validation, and data-loss protections must remain adequately covered.
- Review the test diff for unnecessary scope before the first validation run, not after the user questions it.

### Running checks

- Before validation, choose the smallest checks supported by `./scripts/dev.sh` that verify the changed behavior. Identify what a failure would cause you to change. If the script only supports a whole target suite, use it without adding test infrastructure just to narrow execution.
- When changing system dependencies, update the development Dockerfile, production Dockerfile, and native CI installation together. Rebuild the affected development image with `./scripts/dev.sh compose build <service>` before validation; bind-mounted code does not update installed binaries.
- Changes to shared prompts, tool schemas, settings defaults, or error contracts require the complete affected target test suite before handoff. Update affected expectations in the same change, and distinguish local validation from CI verification.
- A failing baseline run is optional. Run it to resolve uncertainty about the cause or whether the regression test detects the bug, not merely to complete a red-green sequence.
- Use known suite duration plus a timeout margin; allow a generous timeout for full suites of unknown duration. After interruption or truncated output, inspect captured results and execution state before deciding whether another run is necessary.
- Repeat a check only after a change that can affect its result or to investigate a specific unresolved failure. Formatting-only changes require formatting/lint checks, not another functional test run.
- Broaden validation only for a concrete risk that narrower checks do not cover or an explicit user requirement. Preserve necessary security, permission, input-validation, and data-loss coverage; those categories alone do not justify additional suites.
- Before repeating or broadening a check, state the specific reason in one short sentence. Stop when the selected checks pass. Committing or writing the final response is not a reason to rerun them.
- Documentation-only changes need a diff review, not application tests or builds.

Run the applicable checks through `./scripts/dev.sh`. See the [development guide](docs/development.md#checks-migrations-and-evaluations) for commands.

For UI changes, verify the affected interaction. Check desktop and mobile when layout or responsive behavior is affected, and light and dark mode when theme-dependent appearance is affected; do not automatically require all four combinations for every UI change. If visual verification is unavailable, state that briefly and request screenshots only to resolve a concrete visual uncertainty. For API errors, verify both the backend contract and the human-readable frontend message.

## CI and Releases

- Read [CI and Releases](docs/ci-and-releases.md) before changing CI, packaging or publication. Pull requests never publish or receive release secrets; CI never deploys or prunes deployment storage.
- Use the documented release workflow, not manual tags or version bumps. Add contiguous English `Release-Note: <category>: <text>` trailers for noteworthy non-merge commits.
- For Agent setup or updates, follow [Computer Maintenance](docs/computer-maintenance.md). Use the running backend's exact commit, not a branch; preserve existing credentials and workspaces.

# Tool permissions

Extend the existing `ToolAction`, permission resolver, and grants. Do not add another permission engine.

## Action contract

- Declare a stable `capability`, German `label`, and explicit `category` on every `ToolAction`.
- Reuse existing capabilities. The same capability must always have the same category and explicit default.
- Categories: `read`, `read_sensitive`, `write`, `delete`.
- Reading a secret is `read_sensitive`; storing or changing one is `write`.
- Creating an empty file is `write`; explicitly removing or clearing existing content is `delete`.
- Declare `allowed_policies` and `configurable` when an action restricts the standard policy choices.
- `mutates` remains execution metadata for retry accounting, not a permission category.

```python
ToolAction("example.write", "Eintrag erstellen", category="write", mutates=True)
```

The `secrets.access` check for saved secrets uses the effective trust of the run. `disabled` turns off automatic access, not manual approval. A grant covers only the named credential IDs and is bound to the session, profile and trust; a collection grant cannot authorize a saved secret. A hard tool denial still wins.

## Defaults and overrides

- Resolution follows existing override precedence, then the action's optional `default`, then the saved private/public preset's category baseline and named automatic capabilities. `ToolAction.default_policy(settings)` handles this fallback and allowed modes; adapters declare no separate trust defaults.
- Session trust is a source classification, not a replacement for model-bound policy selection. Public models use the supplemental `session.read_sensitive` action (`read_sensitive`) for another private session or discovery explicitly including private sessions. Ordinary reads and public-only discovery keep their existing `read` actions. Private models use ordinary reads for both session classifications. Disabling model distinction makes models effectively private; source filters and permission selection use that same effective model trust.
- `ask_all`, `balanced`, `ask_changes`, `ask_delete`, and `auto_all` are fixed, trust-independent presets. Private models default to `ask_changes` (Komfortabel), public models to `balanced` (Ausgewogen). All except `ask_all` automatically permit public research, ordinary session reads/searches, memory reads, session-file reads/writes, file provision, media processing/generation, skill loading, current-session tool-result reads, and listing the user's computers. Selecting a computer remains a separate write action. Memory audience filters remain binding. `session.read_sensitive` retains the sensitive-read category baseline. `browser.use` and browser Python (`browser.code`) default to AUTO only for Build-based profiles outside `ask_all`, and ASK otherwise. All presets ask for the personal variable collection unless a policy override or grant applies. Saved secrets use their per-entry mode instead, subject to hard tool restrictions. Other capabilities inherit the category baseline. Search/fetch has no unconditional action default; `ask_all` also asks for these actions. Downloads retain their independent destination-write check. The configuration endpoint derives the displayed category baseline, additional permissions, and additional confirmations from the same definitions.
- A single allowed policy does not imply a default. Declare the default explicitly, including for non-configurable actions such as `permissions.request`.
- Profile rules and hard boundaries still apply. Changing a preset does not delete overrides.
- `session.handoff` targets an owned chat or creates one with or without a project. Approval in the web UI is bound to the destination, action, and exact brief. A note does not start or steer a run. Approved starts in existing chats use their queue. `project.create` separately approves creation by name, without execution defaults. Neither action runs from Plan-based, delegated, automated, or handoff-started runs.
- Profile tool availability and shell prefixes use existing sparse overrides. Global tool disablement remains binding. Built-in access overrides require administration scope; ordinary users can override only their owned profiles when permitted.
- Integration connection/resource policies and their scoped profile overrides remain authoritative over the shared default. Global built-in action overrides do not cap integration permissions. New connections must not materialize implicit defaults as saved rules.
- Frozen delegation defaults must remain frozen when the live preset changes.
- Tool availability changes apply when the next tool offer is built. A Responses request can retain an identical historical schema for cache reuse even when the tool is no longer executable; see [prompt construction](harness.md#prompt-construction-and-cache-stability). Already offered or started calls may still execute; there is no general immediate revocation of a model round. Keep existing execution and post-approval checks. Cancellation does not undo external effects.

## Authorization

- Declare all supported actions, but authorize only those required by the concrete call, before effects.
- Bind each request to its actual owner, computer, path, connection, and resource as applicable.
- Connection discovery retains its integration policy target while omitting resource overrides. Additional file permissions remain independent of the connection.
- Copying needs source-read and destination-write permission. Revalidate after approval.
- POSIX shell execution revalidates the inspection revision before startup. Ordinary directory targets bind the path, filesystem/device identity, inode, and mode, not directory size or modification/change timestamps; they do not snapshot their contents. A verified `/dev/null` redirect also ignores modification/change timestamps, but still binds the device identity. File and executable metadata, explicit toolchain-listing fingerprints, and no-follow checks remain binding.
- Windows PowerShell inspection uses built-in parameter metadata to recognize static file operands of `Start-Process` and `Invoke-WebRequest`, including relative paths, without treating URLs and ordinary arguments as file targets. Unresolved path operands mark the inspection incomplete.
- Remote descriptions and MCP hints never define categories or grant authority.
- Use `request_session_permissions` to prepare known access before enabling unattended automations or when the user explicitly requests advance permission preparation, not routinely before interactive work. Ordinary tool calls retain their execution-time authorization checks.
- Extend existing catalog/permission tests for new classifications and resource boundaries.

### Parallel reads

The runtime overlaps at most four consecutive calls explicitly opted in by a
host-owned `parallel_read` declaration. Read categories alone, shell analysis and
external tool hints never opt a handler in. All declared actions must still be
non-mutating reads. Opted-in handlers must not access the caller's database
session, approval callbacks, files, or shared mutable runtime state; credential
refresh may use its own transaction and locking. Registry preparation,
authorization and post-approval checks remain serial and precede each handler.
Only handler I/O overlaps. Microsoft 365 mail, calendar, To Do and OneDrive reads opt in;
downloads, writes and other tools remain serial barriers.

Results are persisted in model-call order, not completion order, preserving the
live and replayed history. Immediate pre-execution rejections also wait for
earlier results. Duplicate calls drain earlier results before execution.
Explicit denial during preparation prevents admission of later calls; reads
already started may finish. Cancellation cancels and joins outstanding reads.

## Reusable approvals

- New run/session grants use the action's declared category (`read`, `read_sensitive`, `write`, `delete`) and its host-derived resource. The central matcher lets `write` also satisfy `read` on the same scope and lifetime. Delete and sensitive read remain independent; a write grant stays one revocable row. The existing resolver still checks the concrete capability's effective policy before grants; disabled actions and hard boundaries remain binding. `working_directory.external` is a profile-controlled file-access rule, not a shell rule.
- Model and reasoning overrides do not clear session grants. Grants remain bound to the agent profile and effective model trust; mismatched grants do not authorize access.
- New project sessions with an available model receive one revocable recursive `category.read` session grant for the configured project directory on the matching selected computer, only when effective profile/model-trust settings allow automatic filesystem reads and do not disable external-directory access. Resolve any initial command's profile and model before creating the grant. No write, delete or shell rights are added. Existing sessions and revoked grants are not automatically backfilled; normal hard boundaries and sensitive-data checks remain binding.
- After successful approval resumption, a new file grant replaces older file grants fully covered by its category, path scope and lifetime within the same session, profile and trust binding. Run grants replace only grants from that run; session grants can also replace run grants. Approval history remains unchanged. Failed resumption leaves older grants untouched; neither failure nor revocation restores removed grants.
- Existing `PermissionGrant` rows store grants as `category.<category>`. Approval scope payloads use `category`; the matcher no longer supports historical `resource.read`/`resource.write` grants or capability-bound resource grants. Navigation and exact run-action consent keep their existing formats. No database schema or permission engine is added.
- File-only actions and verified regular files require exact scopes. Directories (including requested directory creation) and unknown target types require `recursive: true`, covering the selected path and descendants. Path metadata is resolved after hard policy checks, before matching saved grants or offering consent. Exact grants cannot satisfy recursive requests, and reusable file consent is revalidated after approval. Existing grants keep their stored scope. The approval defaults to the requested path and can offer its direct parent recursively, never a path outside the same computer or session store. These scopes do not authorize shell execution. Normal shell scopes default to `shell_action`, binding the exact command, computer, directory and environment hash; an explicit broader option uses `shell_computer`. Each reported category is checked, and mixed calls recheck all categories after approvals. Inspected paths still participate in hard computer-zone and sensitive-data checks, not workspace consent.
- File and normal-shell approvals share host-generated `grantOptions` (ID, display and scope fingerprint). Decisions accept only an offered option rederived from the validated original scopes. Omitted selection retains the original scope, including messaging decisions. `grantedScopes` records the selected scopes for permission listings. Sensitive, administrator and action-bound restrictions cannot be widened through this selection.
- Approval cards use the host-generated `scopeDisplay` on grant options for compact resource labels, independently of the concrete operation's content. Generic context, lifetime, and revalidation explanations are omitted from the card and scope selector, including stored hints on older requests. Action categories come from the existing shell inspection or grant categories, not risk levels. Full grant descriptions remain available for other channels and as a fallback for older requests; presentation fields do not change grant matching or fingerprints.
- Keep decision-relevant consequences in `display_items` (for example activation state or included deletions); approval cards omit the verbose summary. Supplying display items replaces the generic argument presentation, so include the action content as well. Reusable file-write approvals show resources and rights rather than file-content previews; exact action consent retains those previews. Session-only permission preparation is labelled as granting access without execution.
- One shared field renderer uses `text` and `list` for ordinary content and `code` for commands, source code, and paths. Text/list fields use two columns when the card has room; code spans the full width. Resource labels follow the same distinction, and an identical resource in the visible grant scope is not repeated above the content.
- Requested rights appear as individual, subtly colored outline chips after the grant resource or beside its scope selector: green for read, yellow/amber for write or sensitive access, red for delete, and neutral for navigation. A write grant displays both read and write because it includes read access; delete and sensitive read remain separate. The concrete action content has a subtle background shared by every request type.
- Integration grants reuse adapter resource keys, connection identity and binding revision, across capabilities of the same category, including `write` covering `read`. Never invent broader account or entity hierarchies to make a grant reusable.
- Browser grants bind the isolated chat context, not a viewer. All ordinary actions, observations, and website JavaScript use `browser.use` (`write`). Python additionally requires `browser.code` (`write`) on its existing separate execution resource, preventing an ordinary browser grant from authorizing Python. Build-based profiles default to automatic browser use and Python except in `ask_all`; other profiles default to ASK for both. Explicit overrides remain binding. There is no separate open/attach permission or handoff tool. Manual input is restored after each model action. Website business effects cannot be reliably classified: automatic interaction or JavaScript can submit, purchase or delete data despite an `ask_delete` preset. Chat profiles isolate website state, not unrestricted Python's OS authority. Migration `6b6ce77be67f` discards all saved browser policies and browser-specific grants and expires pending browser approvals, restoring the new defaults without changing other permissions.
- Administrator commands and commands with explicit environment values retain exact command/context grants. Sensitive or otherwise action-bound consent keeps its existing restrictions. The shell inspector reports all `requiredCategories` (`read`, `write`, `delete`); legacy `classification`/`readOnly` remain a coarse mutation projection. Known removal/clearing operations require delete, mixed actions require all categories, and ordinary overwriting remains write. Unknown program effects remain a heuristic limitation.
- Result models mark newly required wire fields with `upgrade_fields`. A response missing only such fields produces the reusable `executionAgent.updateRequired` error; other malformed responses remain protocol errors. Old agents stay connected and compatible operations remain usable. Shell classification/inspection requires `requiredCategories`, including privileged inspection. Agent/backend version equality is not required.
- Data migration `fae8e3fac872` copies explicit `shell.write` policy overrides to `shell.delete` in tools/profile documents only when no delete override exists. It preserves previous restrictions without adding implicit preset rules. Downgrade retains explicit overrides because copied values cannot be distinguished from later edits.
- Data migration `4588bdbaddf6` replaces disabled identity and user-profile tool switches with disabled action policies for both trust levels, including conflicting stored profile overrides. See the [upgrade notes](user/aktualisierung.md#freigaben-und-profilzuordnungen).
- Session-file deletion uses `session.files.delete`, independently of workspace `filesystem.delete`. Existing owner/root/path checks, category grants and configured profile write-path restrictions apply. Shipped Plan asks for computer, shell, and session-file writes/deletes without an extra write-path restriction; its prompt prohibits implementation independently of approvals. Explicit profile overrides remain binding. Migration `39856f53cf7e` resets stored tool presets to private `ask_changes` and public `balanced` and copies explicit filesystem-delete overrides to session-delete overrides only when absent. Other overrides remain unchanged; downgrade retains copied rules and maps `balanced` to `ask_all`.
- Data migration `ab5df5b19220` resets all existing grants and expires pending agent-action approvals once. Users explicitly reconfirm access under the unified rules; navigation can be restored through explicit directory selection. Policies, presets and memory proposals remain unchanged; downgrade cannot restore revoked consent.

## Remaining classification work

File clearing, confidential writes, Memory forgetting, and personal-settings deletion still use their existing bundled checks. MCP/SonoBin and browser code have a coarse `write` category; shell classification remains heuristic. Split concrete operations before claiming that these categories identify every destructive effect. Categories do not provide a sandbox.

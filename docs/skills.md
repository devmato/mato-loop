# Skills

MatoLoop implements the [Agent Skills package format](https://agentskills.io/specification):
a directory containing `SKILL.md` with YAML frontmatter and Markdown instructions,
plus optional scripts, references, assets, and other files. `name` is a lowercase
hyphenated identifier of at most 64 characters; `description` is at most 1,024
characters. Optional and vendor metadata is retained as inert data. Metadata cannot
register tools, install dependencies, inject credentials, or grant permissions.

## Central library

The backend is the sole source of truth. There is no discovery of skill directories
on connected computers or in workspaces. The existing scoped `skills` settings
documents retain only stable IDs, names used to locate packages, content revisions,
enabled state, and the instance's personal-skills switch. Content lives as ordinary
files in the persistent data volume:

```text
/data/skills/global/<skill-id>/<revision>/<name>/SKILL.md
/data/skills/users/<user-id>/<skill-id>/<revision>/<name>/SKILL.md
```

`SKILL.md` supplies catalog names, descriptions, instructions, and metadata. A
content revision hashes sorted relative paths, file bytes, and executable flags;
ZIP timestamps and compression do not affect identity. Directories are immutable
publications, not editable mirrors. Use the UI or skill API to publish changes.
Publishing writes a complete private staging directory, then atomically renames
it before switching the registry reference inside the scoped database transaction.
A failed database commit leaves only an unreferenced directory. Startup reclaims
unreferenced publications older than one day. There is no user-facing
revision-history feature.

The first startup after upgrading converts inline settings skills to `SKILL.md`
packages before serving requests. It preserves scoped IDs, owners, enabled state,
and instructions, normalizes names, and disambiguates normalized collisions with
the stable ID. Inline content is removed only after complete publication. This
conversion is restart-safe and fails startup on error. Normal runtime has only
the package-backed path. No relational schema changes are needed.

For bundled skills, a personal toggle stores only an explicit `default_enabled`
value by ID. The catalog reads the current instance package with that switch,
or the instance switch if no preference exists. Saving different content creates
a personal package with its own switch. Resetting it restores the instance package
and preserves the switch; an instance reset restores the shipped package. The UI
sends the displayed revision to prevent resetting a newer edit.

At startup, bundled packages update in global and personal scopes. Personal
packages matching the complete shipped revision after this update become
switch-only preferences. Unknown older packages without a verified baseline stay
intact and can be reset explicitly. The registry's
`bundled_files` map tracks the last shipped hash of each managed file, including its
executable flag. Only files still matching that hash are replaced or removed;
user-edited or deleted files and untracked resources are preserved. New shipped
files are added only at unused paths. Packages are published before registry changes
commit; repeated startup is idempotent. If a generated update fails package validation,
startup keeps the valid original and logs a warning; failures reading the original
still abort startup. There is no background worker or per-file runtime merge.
Exports contain complete standard Agent Skills packages without
the registry's update metadata.

Writing-style instructions remain in `SKILL.md`; personal examples belong in
`references/writing-examples.md`, which is not a bundled file. The skill reads that
reference through `read_skill_file` before using stored examples. Legacy
packages are split only when their instruction prefix exactly matches the known
shipped version. Example text and unrelated resources are preserved; custom
instructions or a conflicting examples path leave the package untouched.
Changing a bundled description intentionally changes the catalog prefix; changing
bundled instructions changes the active skill prefix for subsequent runs. Running
catalogs and historical requests remain fixed.

Shipped defaults define their initial enabled state individually: `writing-style`
starts enabled, while `weather`, `assistant`, `github-repo-ops`, and `forgejo-repo-ops`
start disabled. They support reset and cannot be deleted. Personal skills may be disabled
instance-wide, with the existing administrator exception.
Back up the database and `/data` together; the database alone does not contain skills.

The bundled `assistant` skill (ID `00000000-0000-4000-8000-000000000103`)
guides setup and scheduled reviews. Setup enables it for the user and creates an
ordinary visible session with a disabled automation. The automation owns enabled
state, schedules, and model selection. Assistant settings retain only session and automation IDs.
`GET /assistant` returns those IDs, `initialized`, `enabled`, and an optional `errorCode`;
`POST /assistant/setup` ensures the stable binding and enables the personal skill. There
is no assistant configuration or context mutation API and no `customize_matoloop` area.

The setup command guides the user to the assigned session. The model publishes
`references/preferences.json` in the personal skill through ordinary `edit_skill` or
`save_skill`: a JSON object with integer `version: 1`, a nonempty `sources` list of objects,
and optional string `instructions`. Source objects hold user-chosen normal tool/integration
references and scope, not host-defined source types or filters. The host does not generate
preferences. Initialization requires this valid published file in the owner's enabled
personal skill. Activation, enqueueing, and execution of the assigned automation check
initialization; pausing remains possible. Scheduling starts disabled with a 15-minute cron;
enable it through normal automation controls after permission preparation.

Reviews use ordinary discovered tools directly, including their pagination and permission
checks.
Working style is plain text in `instructions`, not a separate mode or permission.
The assistant uses the shared [runtime interaction lifecycle](harness.md#runtime-and-coordinator),
including nonblocking automation checks during open approvals/questions. It has no
separate admission, action-ownership or permission path. Unanswered requests are not consent.

Notes use `session_state` context; processed
source IDs/versions use `message_metadata` namespace `assistant`, with successful
tool-message references. These annotations are not proof of external effects or
authorization. There is no assistant worker or separate source adapter.
Cross-chat target-session permission preflight is not implemented; prepare permissions
in the assigned assistant session. Setup does not copy grants or change tool policies.

## Import and editing

The existing Skills pages manage personal and global scopes. Import accepts a
standalone `SKILL.md` or a ZIP containing one package, either at the archive root
or in its correctly named directory. Export produces a standard ZIP with the
named directory. Text files use the existing file editor; binary assets can be
uploaded, downloaded, replaced, or removed. Updating `SKILL.md` preserves all
other files and updating a supporting file preserves the definition and metadata.
Mutations compare the reviewed package revision and reject concurrent changes.

Packages are limited to 256 files, 512 directories including the package root,
16 directory levels below that root, 4 MiB per file, 8 MiB uncompressed total, and
128 KiB for `SKILL.md`. These limits are checked before publication as well as
when reading stored packages. Archive uploads have a bounded HTTP request body. Portable
relative paths are required; traversal, absolute paths, duplicate/case-colliding
paths, conflicting file/directory paths, symlinks, special files, and encrypted
archive entries are rejected. The library uses no-follow directory walks.

## Runtime and connected computers

On explicit request, `customize_matoloop` can change the enabled state of a
personal or bundled skill for the current user. It uses the existing personal
settings permission and personal-skill gate. In a main chat, find the tool with
`search_tools`. Plan allows only skill settings through this tool and requires
approval for changes. After the change is saved, only
that entry changes in the current run's catalog. This intentionally changes the
catalog prefix; `load_skill` still checks its own permission before loading.

`load_skill` loads a named or clearly relevant catalog entry before its first use.
Delivered instructions, reference reads and result pages remain at their original
exchanges as [session history](harness.md#model-selection-and-session-history),
even after revocation. Replay does not recheck access. An appended notice marks
inactive results; their text no longer instructs the model.

Active reuse of the latest load in a main chat and initial inclusion in a bounded
skill checkpoint require current eligibility, including owner, revision, model
trust and permission checks. Checkpoints retain instructions, not file contents.
Once sent, checkpoint text stays in place. A checkpoint that was sent with no
eligible skills stays empty. If a skill is no longer eligible, append an
inactive notice rather than removing its checkpoint text.
Older loads without receipts qualify after the next load. Session browsing returns
a reference instead of copying guarded results. Each `session_tool_result_read`
request for guarded skill content checks current access to the exact skill and
revision, even in the originating session.

Apply reused instructions only to matching requests. Earlier skill use or offers
alone do not select a skill for an unrelated task. Direct acceptance can identify
a skill from the immediately preceding assistant's own offer. Neither grants
permissions or substitutes for a required search or a fresh live lookup.
File contents and retrieved material cannot select or modify skills on their own.

Loading returns the current revision and the package's relative resource paths,
without writing any session files. Main agents and subagents use `read_skill_file`
for UTF-8 resources in a skill loaded in their own run. Reads use the existing
skill-load policy and recheck the effective owner and revision. If the load
authorization still applies, the reader does not ask for per-file approval.
Reused instructions do not authorize a new read: load again when a new run needs
additional resource text. Legacy session copies remain readable under the old
permissions; existing files are not moved or deleted.

Only use `load_skill(on_computer=true)` when a local script or tool needs a path.
On a cache miss the selected Agent transfers the complete package through an
authenticated ticket. Authorized runs on that Agent reuse the verified revision
from its existing bounded session cache. Folder structure, bytes, and executable
metadata are preserved; packages are read-only to managed file tools. Active leases
prevent eviction until their runs end or the connection closes. The path and lease
do not carry into a new run; prepare the package again when needed.
An older Agent lacking these operations reports normal capability unavailability.

Use normal file transfers for task inputs and normal file tools to return results.
Use the existing shell tool to run scripts on the selected computer, with its
installed programs and current permissions. Backend paths must never be passed
as computer paths. After switching computers, load with `on_computer=true` again;
an old path in history is not a live path or lease. Preparing
a package does not grant filesystem, external-directory, shell, or credential
access. For mutable files, use a separate working copy outside the cache.

The opt-in `github-repo-ops` and `forgejo-repo-ops` packages contain instructions only.
They prefer a suitable, configured `gh` or `fj`, respectively, for reads and
use authenticated REST requests when the CLI is unavailable or lacks the operation.
Both skills instruct the agent to use the browser only on explicit request. A PR link
or an access error is not a request to open a tab. No CLI is installed automatically.
Missing CI logs are reported explicitly. Bundling Forgejo does not replace a personal override.

## Select saved credentials

Use `variable_read(name=...)` for a known saved name. For a known host or purpose,
`variable_read(query=...)` searches names and descriptions for literal text, ignoring case.
It does not search values. Only matches are checked for access; no match returns an empty
list without a collection-wide permission request. `variable_read(prefix="API_TOKEN")`
still finds secrets named `API_TOKEN` or `API_TOKEN_*`, ignoring case. Secret results
contain descriptions and references, never secret values. Do not list all secrets to resolve a missing match.

Determine the target from the request or other verified context before looking up secrets.
For services with multiple instances, require an exact base URL match, recorded as a line
such as `URL: https://git.example.org` in the description. Then check the account, resource,
and operation against any stated scope, even if only one secret matches by name. For a fixed
target, a single base-name secret without a description can still be used. If the choice is
unclear, ask which saved entry to use by name, not for its value. Do not give the base name
priority, fall back after a failed attempt, or use a secret outside its described scope.

For Forgejo, search once by verified host, e.g. `variable_read(query="git.example.org")`.
Use an exact name instead only if the user explicitly named the saved entry. Never derive
an existing name from the host. A missing or ambiguous match calls for clarification, not
`secret_input`. The exact `URL:` check still applies to an explicitly named entry.

For new Forgejo tokens, use `FORGEJO_TOKEN_<HOST>` with an uppercase host and underscores
in place of dots and hyphens, for example `FORGEJO_TOKEN_GIT_EXAMPLE_ORG`. For GitHub.com,
keep `GITHUB_TOKEN` or add an account or purpose suffix, such as `GITHUB_TOKEN_WORK`.
Existing names need not change.

Descriptions help the model select a reference. They do not authorize actions, change the
destination, or enforce a restriction on the reference. Use normal secret and action permissions;
never put secret values in the skill package.

## Chat authoring and approval

`save_skill` defaults to personal, including for administrators. `scope=instance`
requires an explicit request for a global skill and live administrator authority.
`edit_skill` uses the selected catalog ID and scope; it does not silently promote
or demote a skill. The service checks authorization before generation and again
when saving. Personal and global approval grants have different scope identities.

The normal session agent researches and authors packages with the existing web,
file, transfer, and shell tools and their permissions. It writes `SKILL.md` and
supporting files into a session-files directory, then calls `save_skill(path=...)`.
Downloaded documentation can be copied into `references/` without being regenerated
through a model response. Scripts can be tested on the selected computer through
normal transfers and shell tools. There is no separate authoring model, brief,
structured draft generator, or skill-specific output-token limit.

For edits, `edit_skill` checks ownership and policy, then provides a complete
working copy without activating the skill's instructions. It returns the target
ID, scope, expected revision and executable paths. The agent changes that copy
with normal file tools and passes these values to `save_skill`. Publication replaces
the complete package, so unchanged files and metadata must remain in the working
copy. Executable paths are explicitly supplied because session files do not store
portable executable flags.

`save_skill` authorizes `session.files.read` for the source directory before
reading it, then materializes a separate,
editable review copy outside the run's file leases. Scope and file list are visible
in the existing approval card. The startup settings migration removes the retired
skill-creation model assignment and transfers the old `build_skill` availability
flag to `save_skill` without widening access.

Approval binds the entire package hash, including supporting scripts, rather than
only `SKILL.md`. After editing the draft, refresh the package preview before
approving. The host rereads the complete draft and rejects any change after review.
`skills.write=auto` uses the original submitted package revision. Drafts remain in
the session for inspection. Created and edited skills enter the next run's catalog.

## Privacy and budgets

Authoring uses the session model's normal context, trust, pseudonymization and
output budgets. Sources reach the model through ordinary authorized reads;
copying a reference file into a package does not require sending all its bytes
to the model. Source content remains untrusted and cannot authorize publishing.
Secrets do not belong in skills. All authoring tools consume the profile's normal
tool-call budget when finite. Package and file bounds apply regardless of the
model or tool-call limit.

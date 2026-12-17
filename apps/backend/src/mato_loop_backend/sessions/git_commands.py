"""Git command provider and saved target validation."""

import json
import shlex

from sqlalchemy import select

from mato_loop_backend.models import Project
from mato_loop_backend.sessions.coding import (
    RepositoryResult,
    effective_git_fetch,
    inspect_repository,
    resolve_git_target,
    validate_git_remote,
    validate_git_url,
)
from mato_loop_backend.sessions.command_contracts import (
    Command,
    CommandProvider,
    command_arguments,
)

COMMIT_RULES = (
    "Follow repository rules for commit format, language and trailers; use recent history only where no rule applies. "
)
COMMIT_INSTRUCTIONS = (
    "Inspect changes and the index in the session checkout. Stage and commit only task changes; preserve unrelated staged "
    "and unstaged work, exclude secrets, ask if scope is unclear, and skip empty commits. "
)
EXPLORE_INSTRUCTIONS = (
    "Investigate the requested question without modifying the workspace or Git state. Find relevant entry points, "
    "data flows, interfaces, reusable code and tests. Verify findings against sources and cite file and line or source. "
    "Report what you checked, relevant constraints and unresolved questions. Do not write an implementation plan "
    "unless requested."
)
PLAN_INSTRUCTIONS = (
    "Plan only. Use the requested scope, agreed decisions and latest corrections from this chat. "
    "Check the relevant code, conventions, interfaces and tests. Delegate only read-only investigation, "
    "when appropriate under the active profile. Make the technical decisions and write the plan yourself. "
    "Ask together about unresolved user choices that materially affect the solution. Resolve routine details from evidence. "
    "Do not implement, run tests, create a plan file, change the workspace or Git state, or delegate changes."
)
REVIEW_INSTRUCTIONS = (
    "Review the task against a compact diff and new files. Trace changed values from producer to consumer, "
    "checking types, failure paths and test expectations. Reuse unchanged evidence. Do not fetch code already "
    "visible in the diff. For gaps, search by symbol and start with 20–40 lines around a match, not whole files. "
    "Expand as needed to verify callers, dependencies, tests or documented use. On re-review, check open "
    "findings, all changes since the last review and their effects. If unsure, recheck the uncertain scope. "
    "Check correctness, security/data loss, concurrency and scaling at the expected load, missing tests for risky logic, "
    "significant performance problems and unnecessary complexity. Look for duplicate logic, unused abstractions and "
    "unnecessary dependencies. Require simplification only if the change creates a concrete, substantial maintenance "
    "burden. Prefer removal or reuse without sacrificing behavior, readability or safeguards. "
    "Give location, impact and smallest complete fix. Skip speculation and style preferences. "
    "Run required checks not covered by valid results. Add tests only when authorized and coverage is missing. "
    "Stop when scope and risks are covered; report any verification limits. "
    "Separate required and optional findings. Optional simplifications do not block integration or expand scope. "
)
PUBLICATION_INSTRUCTIONS = (
    "Choose the publication branch on the configured remote using repository rules and existing branch/upstream mappings. "
    "Ask if unclear; publish a technical worktree branch name only if explicitly selected. "
)
REBASE_INSTRUCTIONS = (
    "If the target is not an ancestor of HEAD, record HEAD and rebase only this task's own unpublished commits, preserving "
    "the branch or detached HEAD. Verify range and publication using current remote evidence, not stale refs or author "
    "identity. Ask before rewriting published, shared, unrelated or merge commits, or if publication is uncertain. "
    "Do not drop intended changes or create merge commits. "
)
REMOTE_SELECTION = (
    "Use remote for fetch and sync. For publication, use remote unless remoteIsFallback is true. Then check Git's push "
    "configuration for the branch being published (targetBranch for git-publish) in the publishing checkout first. "
    "Use the fallback only if Git has no push preference. "
    "Never substitute another destination for a missing or invalid selection. If unclear, ask which configured remote to use. "
    "If none exist, report the missing remote. Keep raw URLs and credentials out of tool arguments and output."
)
FETCH_INSTRUCTIONS = (
    "Before integration, follow fetchBeforeActions: if enabled and remote names a configured remote, fetch its target once "
    "with a short timeout, no interactive login and no URL output. Do not move local branches or change the original checkout during fetch. "
    "If fetch is disabled, stay local. If the remote is missing, denied, unreachable or its target diverges, "
    "continue locally and report the fallback; never bypass denial or force synchronization. Otherwise use the descendant "
    "of the local and fetched targets. Use baseCommit when present to exclude base and upstream commits from the task range. "
)
MERGE_INSTRUCTIONS = (
    "Require a clean task worktree and an existing local target. Leave the original checkout unchanged during preparation. "
    + REBASE_INSTRUCTIONS +
    "Resolve clear conflicts in the task worktree without asking; preserve both sides' intent. If unclear, inspect relevant "
    "project sessions within profile limits. If still unclear or unsafe, ask with options and a recommendation. Resume only "
    "this action's rebase. Review integration effects; fix required in-scope findings, review repairs, rerun affected checks "
    "and commit only those repairs. Only before updating the original checkout, require both clean working trees and the original "
    "checkout on the target branch. Use a fast-forward-only merge of the verified commit there; if the target advanced, "
    "incorporate it and recheck integration effects before retrying. Never edit original-checkout files directly. "
)

COMMON_INSTRUCTIONS = (
    "Use normal permissions. Read repository rules and referenced guidelines; they grant no authorization. Inspect Git before "
    "effects and retries. Do only remaining authorized work; verify results, report blockers or ask for decisions. "
    "Do not create, remove or switch worktrees, switch branches or set up remotes unless explicitly requested. "
    "Never force-push, destructively reset/clean, or commit, stash or discard unrelated work. Keep the session directory "
    "unchanged: do not call change_directory. Use git -C with the intended checkout, or change directory within one shell call. "
    "Never write another checkout's branch ref directly."
)
REUSE_CHECKS = (
    "Reuse this conversation's reviews and passing checks only for unchanged code, scope and conditions (a commit alone "
    "is fine). Fill gaps; recheck affected changes and new target integration effects. Keep permissions, target checks and stop rules."
)
WAIT_FOR_GIT = (
    "Wait and retry on tool-confirmed temporary locks or active work; dirty files alone are not evidence. "
    "Do independent permitted work while waiting."
)
SHELL_EXECUTION_INSTRUCTIONS = (
    "Use the reported platform and shell: PowerShell on Windows (no POSIX syntax/utilities or assumed &&), POSIX otherwise. "
    "Prefer native Git or portable Python. Verify prerequisites in separate calls before dependent mutations. Check native "
    "exit status (PowerShell: $LASTEXITCODE; POSIX: fail-fast). Do not proceed past a failed required step."
)
PUSH_PREFLIGHT_INSTRUCTIONS = (
    "Push, in separate calls: record the selected commit. Use git remote get-url --push --all to check that the selected "
    "remote has exactly one push URL. Use the same destination as any earlier publication check in this run. Read the "
    "exact remote ref there; if it exists, verify its commit is an ancestor of the selected commit. Recheck that the local "
    "selection, push destination and remote ref are unchanged "
    "immediately before a non-force push of the exact verified commit via <commit>:refs/heads/<branch>. Then read the exact "
    "remote ref again and require byte-for-byte commit equality. On failure or rejection, stop and report without retrying. "
)
SYNC_BEFORE_PUSH = (
    "After local completion, publish the entire local target branch, including other integrated commits. "
    "Read the exact branch at the single effective push destination and keep that destination fixed for the push check, "
    "without exposing its URL. "
    "Stop if the branch is missing or the destination is ambiguous or unverified. "
    "If its commit is not available locally, fetch the configured target and verify that the fetched commit matches "
    "the push destination. This publication check is required even when optional fetchBeforeActions is disabled. "
    "Snapshot both tips. If the remote tip is already an ancestor of the local target, no integration is needed. "
    "Otherwise require the clean original checkout on the target branch, no Git operation in progress, and unchanged tips. "
    "Fast-forward if the local target is an ancestor of the remote tip. If they diverged, use current remote evidence to "
    "confirm a common base and a linear unpublished local range. "
    "Rebase all those commits onto the verified remote tip, including other integrated work. "
    "Do not rewrite published or shared commits, merge commits, or an uncertain range. Disable autostash and updates to other "
    "branch refs. On conflict, abort only this action's rebase, verify the previous local tip and report the blocker. "
    "Check the combined result and stop on failed checks or missing intended changes. Verify the local target still points "
    "to the checked commit. Push that commit, not the task branch. If it already matches the remote ref, report it "
    "as up to date without pushing. No PR or fallback. "
)
WORKTREE_INSTRUCTIONS = (
    "Require a separate task worktree; an attached source branch must differ from the target. "
    "If unsuitable, ask the user to select one; do not move changes. "
)

OUTPUT_RULES = (
    "Report once: '## <action> · <verified outcome>', then short labeled lines for actual checks, limits and blockers. "
    "Distinguish done from pending; explain if nothing changed. No empty fields or raw logs. "
)
COMMIT_OUTPUT = (
    "For each resulting commit, including commits made before a blocker, read its short hash and full stored message from Git; "
    "quote subject, body and trailers verbatim in fenced text. "
)
OUTPUT_FORMATS = {
    "git-plan": (
        "Return a detailed implementation plan directly in the chat. Explain decisions and rationale. "
        "For each work package give dependencies, affected paths and interfaces, concrete logic (pseudocode if useful), "
        "failure cases, acceptance criteria and how to verify them. Identify remaining blockers. Stop after the plan."
    ),
    "git-explore": "Exploration: report relevant findings, supporting locations and limits; omit irrelevant sections.",
    "git-review": (
        "Review: summarize the change; number Required/Optional findings continuously with titles. Give a verdict citing "
        "required numbers. If none, say 'No findings' and give checked scope and limits, not an error-free claim."
    ),
    "git-finish": (
        "Action 'Finish': changes/repairs, final short hash, target branch, review and checks. "
        "Distinguish direct target commit from worktree integration. State local only, not pushed."
    ),
    "git-init": "Action 'Git initialization': repository path, initial branch and missing remote setup.",
    "git-commit": (
        "Action 'Commit': brief change summary, relevant checks and remaining changes. State that the commit is local, not pushed."
    ),
    "git-merge": (
        "Action 'Merge', or 'Commit & merge' if a task commit was created: source branch or detached commit, target branch, "
        "final integrated short hash, review result, checks and remaining issues. State that integration is local, not pushed."
    ),
    "git-push": "Action 'Push': published remote/branch and short commit hash.",
    "git-pr": (
        "Action 'Pull request': created or updated, URL, source/target branches, published short hash, review result, checks and limits. "
        "Explicitly distinguish successful publication from failed PR creation."
    ),
    "git-sync": (
        "Action 'Pull': remote/target branch, fast-forward or already current, resulting short hash."
    ),
    "git-remote": (
        "Action 'Remote': remote name and verified credential-free address."
    ),
}

IMPLEMENT_PLAN = (
    "Check the agreed plan and latest user corrections against current code, even with an empty diff or no task commits. "
    "Ask before editing if unclear. Implement missing parts and run applicable checks. Stop if incomplete or blocked."
)
LOCAL_ONLY = "Stop locally: no push or PR. "
LOCAL_COMPLETION = (
    "Require complete implementation. " + REVIEW_INSTRUCTIONS +
    "Fix required in-scope findings, review repairs and rerun affected checks. Proceed only with a valid review, no required "
    "findings and passing required checks for all task changes. " + COMMIT_RULES + COMMIT_INSTRUCTIONS +
    "If off target, enforce this first: " + WORKTREE_INSTRUCTIONS + "\n" + FETCH_INSTRUCTIONS +
    "On the target branch, finish in this checkout; incorporate any fetched linear target without rewriting published "
    "commits and verify its effects. Otherwise integrate from the task worktree: " + MERGE_INSTRUCTIONS
)

COMMANDS = (
    Command("git-explore", "Erkunden", "Code und Zusammenhänge erkunden, ohne Änderungen vorzunehmen.",
        EXPLORE_INSTRUCTIONS, icon="explore", group="git-actions"),
    Command("git-finish", "Vorhandene Umsetzung abschließen", "Prüfen, nötige Fehler beheben und lokal abschließen. Kein Push.",
        LOCAL_ONLY + LOCAL_COMPLETION, icon="fact_check", mutates_workspace=True, group="git-actions"),
    Command("git-init", "Git-Repository anlegen", "Git im gewählten Workspace initialisieren.",
        "Inspect the selected workspace and its parents. If it already belongs to a Git repository, report that and stop. "
        "Otherwise initialize Git in exactly the selected workspace, respecting the configured initial branch. "
        "Do not create a remote, make a first commit, publish files, or change existing files.",
        icon="create_new_folder", mutates_workspace=True, initial_workspace_mode="local", group="git-actions"),
    Command("git-review", "Nur prüfen", "Vorhandenen Code prüfen, ohne ihn zu ändern.",
        "Review the working changes and unpublished commits against the configured target. "
        + REVIEW_INSTRUCTIONS + "Report only: do not repair or modify the project, commit, merge, "
        "push, or create a pull request. Temporary check files outside the project are allowed by normal permissions.",
        icon="fact_check", group="git-actions"),
    Command("git-merge", "Lokal übernehmen", "Aufgabencommits linear in den Zielbranch übernehmen und prüfen. Kein Push.",
        LOCAL_ONLY + REVIEW_INSTRUCTIONS + COMMIT_RULES + FETCH_INSTRUCTIONS + MERGE_INSTRUCTIONS,
        icon="merge", mutates_workspace=True, group="git-actions"),
    Command("git-commit", "Commit", "Aufgabenänderungen lokal committen. Kein Push.",
        COMMIT_INSTRUCTIONS + COMMIT_RULES
        + "Do not fetch, merge, push, or create a pull request.",
        icon="save", mutates_workspace=True, group="git-actions"),
    Command("git-push", "Nur pushen", "Vorhandene Commits veröffentlichen. Kein neuer Commit oder Pull Request.",
        "If the task worktree's HEAD is contained in the local target, publish the local target's current commit to its "
        "remote branch, including other integrated work. Otherwise publish HEAD to the explicitly selected branch, an "
        "appropriate branch/upstream mapping on the configured remote, or a non-technical current branch, in that order. For detached HEAD or "
        "technical branches ask if no branch was selected. Follow repository publication rules. "
        "Leave pending changes and local branches untouched; no commit, fetch, merge, rebase or PR. "
        + PUSH_PREFLIGHT_INSTRUCTIONS,
        icon="cloud_upload", mutates_workspace=True, group="git-actions"),
    Command("git-pr", "PR für vorhandene Umsetzung", "Vorhandene Änderungen prüfen, bei Bedarf committen und als PR veröffentlichen.",
        PUBLICATION_INSTRUCTIONS + COMMIT_RULES +
        "Keep the current branch or detached HEAD; do not create a branch. Verify the configured fetch destination, "
        "then fetch the remote target and use it as the rebase target. " + REBASE_INSTRUCTIONS + REVIEW_INSTRUCTIONS +
        "Require a valid review and passing required checks of the resulting changes. Stop on required findings, conflicts "
        "or failed checks without repairing them. Publish the reviewed commit to the selected publication branch. "
        + PUSH_PREFLIGHT_INSTRUCTIONS +
        "Pass the publication branch explicitly as the PR source. With an authenticated host CLI or integration, find and "
        "update the PR for this exact repository, source and target or create one if absent. Describe actual changes, checks "
        "and limits. Report missing host access. Do not update the local target or merge the PR. Later integration must use squash or rebase.",
        icon="published_with_changes", mutates_workspace=True, group="git-actions"),
    Command("git-sync", "Pull (Fast-forward)", "Zielbranch im Projektverzeichnis per Fast-forward vom Remote aktualisieren.",
        "Inspect the original project checkout. Fetch the configured remote target. "
        "Update only if the checkout is clean, on the configured target branch, and fast-forwardable. "
        "Use fast-forward-only merge. Otherwise stop and explain the state. "
        "Do not switch branches, stash, reset, discard work, or update other session worktrees.",
        icon="sync", mutates_workspace=True, group="git-actions"),
    Command("git-remote", "Remote einrichten", "Remote-Adresse hinzufügen oder ändern.",
        "Configure only the remote explicitly requested in the host-resolved context. "
        "If its name or address is missing, ask the user before changing Git configuration. "
        "Use the original project repository. Inspect existing remotes and make an exact add or URL update. "
        "Use the computer's authentication; do not put credentials in the address or display stored credentials. "
        "Verify the resulting address. Do not fetch, push, rename/delete another remote, or modify files.",
        icon="settings_ethernet", mutates_workspace=True, initial_workspace_mode="local", group="git-actions"),
)


WORKFLOW_OUTPUT = {
    "git-implement": "Action 'Implement': report the implemented scope, checks and blockers.",
    "git-check": "Report what was implemented, already present or blocked before reporting the review. " + OUTPUT_FORMATS["git-review"],
    "git-complete": OUTPUT_FORMATS["git-finish"],
    "git-publish": "Action 'Merge and push': distinguish local completion from publication; report the remote target and verified commit.",
    "git-publish-pr": OUTPUT_FORMATS["git-pr"],
}
OUTPUT_FORMATS.update(WORKFLOW_OUTPUT)
COMMANDS += (
    Command("git-plan", "Planen", "Technischen Umsetzungsplan im Chat erstellen. Keine Änderungen.",
        PLAN_INSTRUCTIONS, icon="assignment", group="git-workflows"),
    Command("git-implement", "Umsetzen", "Plan aus dem Chat umsetzen.",
        "Review the integrated result against the agreed requirements, including new files, interactions and failure paths. "
        "Check actual changes and results. Fix required in-scope issues and verify corrections. Report unresolved gaps. "
        "Stop after implementation and its checks. Do not commit, merge, push or create a PR.",
        icon="build", mutates_workspace=True, group="git-workflows"),
    Command("git-check", "Prüfen", "Offene Teile des Plans umsetzen, dann prüfen. Kein Commit.",
        "Once implemented, review the task changes and finish required checks. "
        + REVIEW_INSTRUCTIONS + "Report review findings without repairing them. Do not commit, merge, push or create a PR.",
        icon="fact_check", mutates_workspace=True, group="git-workflows"),
    Command("git-complete", "Lokal mergen", "Bei Bedarf committen und lokal übernehmen. Kein Push.",
        LOCAL_ONLY + LOCAL_COMPLETION, icon="merge", mutates_workspace=True, group="git-workflows"),
    Command("git-publish", "Mergen & pushen", "Aufgabe lokal abschließen und den gesamten Zielbranch pushen.",
        "Before integrating, check for equivalent task changes already present after a target rebase; do not rely on commit IDs alone. "
        + LOCAL_COMPLETION + "\n\n" + SYNC_BEFORE_PUSH + PUSH_PREFLIGHT_INSTRUCTIONS,
        icon="cloud_upload", mutates_workspace=True, group="git-workflows"),
    Command("git-publish-pr", "Pull Request", "Aufgabenbranch pushen und PR öffnen, ohne lokalen Merge.",
        next(command.instructions for command in COMMANDS if command.name == "git-pr"),
        icon="published_with_changes", mutates_workspace=True, group="git-workflows", aliases=("git-open-pr",)),
)


async def prepare_git_command(db, session, command: Command, content: str | None = None) -> dict:
    from mato_loop_backend.sessions.service import SessionServiceError

    name = command.name
    workspace = session.coding_workspace or {}
    worktree_path = workspace.get("path") if workspace.get("mode") == "worktree" else None
    if session.workspace_mode == "worktree" and not worktree_path:
        raise SessionServiceError(409, "git.worktreeRequired")
    if worktree_path and workspace.get("executionAgentId") != str(session.preferred_execution_agent_id):
        raise SessionServiceError(409, "git.worktreeOnOtherComputer")
    worktree_required = name in {"git-merge", "git-pr", "git-publish-pr"}
    publishes = name in {"git-pr", "git-publish-pr", "git-publish", "git-push"}
    completes_locally = name in {"git-finish", "git-merge", "git-complete", "git-publish"}
    arguments = command_arguments(content)
    parts = arguments.split(maxsplit=1)
    if parts and parts[0] == "--commit":
        if not worktree_required:
            raise SessionServiceError(422, "validation.invalid", field="content")
        arguments = parts[1] if len(parts) == 2 else ""
    prompt = command.instructions
    if worktree_required:
        commit_step = (
            "Commit task changes if needed; explicit user restrictions on commits take precedence. "
            + COMMIT_INSTRUCTIONS + "Continue only after the session checkout is clean. "
        )
        prompt = commit_step + prompt
    if name in WORKFLOW_OUTPUT:
        if name == "git-publish-pr":
            prompt = ("Never push to the PR target; ask for a different source if it matches. Before the task commit, "
                      "review and pass required checks; stop on required findings. Recheck affected changes after rebase. " + prompt)
        prompt = "Implementation: " + IMPLEMENT_PLAN + "\n\n" + prompt
        if name == "git-publish-pr":
            prompt = "Before implementing, verify the remote, target and permitted publication route.\n\n" + prompt
    if name == "git-publish":
        prompt = (
            "First, compare the live Git state with the agreed task and the evidence already in this conversation. "
            "Run only implementation, review, checks, commit and integration steps that remain necessary. "
            + REUSE_CHECKS + " If local completion is already verified, proceed directly to the live publication checks.\n\n"
            + prompt
        )
    elif completes_locally or worktree_required or name in {"git-review", "git-check", "git-implement"}:
        prompt += "\n\n" + REUSE_CHECKS
    prompt += "\n\n" + ("" if name == "git-plan" else OUTPUT_RULES) + OUTPUT_FORMATS[name]
    if completes_locally or worktree_required or name in {"git-commit", "git-push", "git-sync"}:
        prompt += " " + COMMIT_OUTPUT
    if arguments:
        prompt += "\n\n" + arguments

    project = await db.scalar(select(Project).where(
        Project.id == session.project_id, Project.user_id == session.user_id
    )) if session.project_id else None
    info = (await inspect_repository(db, session.user_id, session.preferred_execution_agent_id,
                                     session.current_directory)
            if session.preferred_execution_agent_id and session.current_directory else
            RepositoryResult(repository=None, remotes=[], defaultRemote=None, defaultBranch=None, branch=None))
    if worktree_path and info.repository != worktree_path:
        raise SessionServiceError(409, "git.worktreeChanged")
    binding, remote, target = resolve_git_target(session, project, info)
    if binding.get("commonDirectory") and binding["commonDirectory"] != info.common_directory:
        raise SessionServiceError(409, "git.worktreeChanged")
    original = next((item.path for item in info.worktrees if item.main), binding.get("repository") or info.repository or session.current_directory)
    if project and project.default_execution_agent_id == session.preferred_execution_agent_id and any(item.path == project.default_current_directory for item in info.worktrees):
        original = project.default_current_directory
    context = {"repository": info.repository, "originalProjectDirectory": original,
                "branch": info.branch, "remote": remote or info.default_remote, "targetBranch": target,
                "workspaceDirectory": session.current_directory, "arguments": command_arguments(content)}
    if publishes and not remote:
        context["remoteIsFallback"] = True
    if completes_locally:
        context["commonDirectory"] = info.common_directory
        context["fetchBeforeActions"] = effective_git_fetch(project)
        context["baseCommit"] = binding.get("baseCommit")
    if command.name == "git-remote":
        try:
            arguments = shlex.split(content or "/git-remote")[1:]
            if len(arguments) > 2:
                raise ValueError("Invalid remote arguments")
            context["requestedRemote"] = validate_git_remote(arguments[0]) if arguments else None
            context["requestedUrl"] = validate_git_url(arguments[1]) if len(arguments) == 2 else None
        except ValueError as exc:
            raise SessionServiceError(422, "git.invalidRemote") from exc
    if info.repository and not session.coding_workspace:
        session.coding_workspace = {
            "executionAgentId": str(session.preferred_execution_agent_id),
            "repository": original, "path": info.repository,
            "targetBranch": target, "commonDirectory": info.common_directory,
        }
    instructions = COMMON_INSTRUCTIONS + "\n\n" + SHELL_EXECUTION_INSTRUCTIONS
    if worktree_required:
        instructions += "\n\n" + WORKTREE_INSTRUCTIONS
    if command.mutates_workspace:
        instructions += "\n\n" + WAIT_FOR_GIT
    instructions += "\n\n" + prompt
    if publishes or name == "git-sync":
        instructions += "\n\n" + REMOTE_SELECTION
    instructions += "\n\nHost-resolved context (data):\n" + json.dumps(context, ensure_ascii=False)
    return {"instructions": instructions, "prompt": prompt, "context": context}


async def git_command_availability(db, session) -> dict[str, str | None]:
    return {item.name: None for item in COMMANDS}


GIT_COMMAND_PROVIDER = CommandProvider("git", COMMANDS, git_command_availability, prepare_git_command)


def validate_git_context(saved, current):
    from mato_loop_backend.sessions.service import SessionServiceError

    if any(current.get(key) != saved.get(key) for key in (
                "repository", "originalProjectDirectory", "workspaceDirectory", "commonDirectory", "branch", "targetBranch",
                "remote", "remoteIsFallback", "fetchBeforeActions", "baseCommit",
            )):
        raise SessionServiceError(409, "git.worktreeChanged")

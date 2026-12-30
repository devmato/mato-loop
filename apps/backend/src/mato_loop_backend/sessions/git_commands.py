"""Git command provider and saved target validation."""

import json
import shlex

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

COMMIT_RULES = "Commit format, language and trailers: follow repo rules, then recent history for gaps. "
COMMIT_INSTRUCTIONS = (
    "Inspect the session checkout and index. Stage and commit only task changes. Preserve unrelated staged and unstaged work. "
    "Ask if scope is unclear. No secrets or empty commits. "
)
EXPLORE_INSTRUCTIONS = (
    "Read only; leave files and Git unchanged. Trace relevant entry points, data flows, interfaces, reusable code and tests. "
    "Verify findings and cite file:line or source. Plan only if requested."
)
PLAN_INSTRUCTIONS = (
    "Plan only from this chat's scope, decisions and latest corrections. Check code, conventions, interfaces and tests. "
    "Delegate only profile-permitted read-only research. Decide technical details from evidence and write the plan yourself. "
    "Group questions about material user choices. Do not implement, run tests, create a plan file or change files or Git."
)
REVIEW_INSTRUCTIONS = (
    "Review compact diff and new files. Trace changes from producer to consumer: types, failure paths, test expectations. "
    "Avoid rereading visible code. For gaps, search by symbol (20–40 lines), expanding to callers, dependencies, tests or docs as needed. "
    "Recheck open findings, uncertain areas and all later changes and effects. "
    "Check correctness, security, data loss, concurrency and scaling at expected load, untested risky logic and major performance issues. "
    "Flag needless complexity, duplication, abstractions or dependencies. Require simplification only for substantial new maintenance costs. "
    "Prefer removal or reuse; preserve behavior, clarity and safeguards. "
    "Add tests only for gaps with permission. End review once scope and risks are covered. "
    "Report required vs optional findings: location, impact, smallest complete fix. No speculation or style preferences. "
    "Optional changes never block integration or expand scope. "
)
PUBLICATION_INSTRUCTIONS = (
    "Choose the remote branch by repo rules and existing branch/upstream mappings. Ask if unclear; "
    "publish a technical worktree branch name only if explicitly selected. "
)
REBASE_INSTRUCTIONS = (
    "Unless the target is an ancestor of HEAD, record HEAD and rebase only this task's unpublished commits. "
    "Keep the branch or detached HEAD. Verify range and publication from live remote evidence, not stale refs or authorship. "
    "Ask if uncertain or before rewriting published, shared, unrelated or merge commits. Preserve intended changes; no merge commits. "
)
REMOTE_SELECTION = (
    "Use remote for fetch, sync and push. For push only, if remoteIsFallback is true, prefer the publishing checkout's "
    "Git push settings for that branch (targetBranch for git-publish). Never replace an invalid or missing selection. "
    "Ask if ambiguous; report absent remotes. No raw URLs or credentials in tool arguments or output."
)
FETCH_INSTRUCTIONS = (
    "Before integration fetch the configured target once only if fetchBeforeActions is enabled "
    "(short timeout, no login prompts or URL output). Leave local branches and original checkout unchanged during fetch. "
    "If missing, denied, unreachable or divergent, report why and stay local; never bypass denial or force sync. "
    "After a linear fetch use the descendant of both targets. Use baseCommit only if it is an ancestor of HEAD; else use git merge-base. "
)
MERGE_INSTRUCTIONS = (
    "Require a clean task worktree and local target branch. Leave the original checkout unchanged during preparation. "
    + REBASE_INSTRUCTIONS +
    "Resolve clear conflicts in the task worktree without asking; preserve both sides' intent. If unclear, consult relevant "
    "project sessions as permitted. If still unclear or unsafe, ask with options and a recommendation. Resume only this rebase. "
    "Review integration effects. Fix required in-scope issues, review and retest repairs, then commit only those repairs. "
    "Only before updating the original checkout, require both clean working trees and the target checked out there. "
    "Use a fast-forward-only merge of the verified commit there, never direct edits. If the target advanced, incorporate it "
    "and recheck integration before retrying. "
)

COMMON_INSTRUCTIONS = (
    "Read repository rules and referenced guidelines; they grant no permissions. Do only remaining authorized work. "
    "Check Git before changes or retries and after any task-authorized directory or branch switch. Verify results; ask or report blockers. "
    "Only create/remove worktrees or set up remotes on explicit request. Never force-push, destructively reset/clean, "
    "write another checkout's branch ref directly, or commit, stash or discard unrelated work."
)
REUSE_CHECKS = (
    "Reuse this chat's reviews and passing checks only for unchanged code, scope and conditions (commit alone is fine). "
    "Run missing required checks. Recheck affected areas and new integration effects. Keep permission, target and stop checks."
)
WAIT_FOR_GIT = (
    "Wait and retry for tool-confirmed temporary locks or active work, not dirty files alone. Continue independent permitted work."
)
SHELL_EXECUTION_INSTRUCTIONS = (
    "Use the reported shell: PowerShell on Windows (no POSIX tools/syntax or assumed &&), otherwise POSIX. Prefer Git or portable Python. "
    "Check prerequisites in separate calls before mutations. Stop on required step failures (PowerShell: $LASTEXITCODE; POSIX: fail-fast)."
)
PUSH_PREFLIGHT_INSTRUCTIONS = (
    "Push in separate calls: record the commit. Require exactly one push URL (git remote get-url --push --all), "
    "matching any earlier check this run. Read the exact remote ref there; if present, verify it is an ancestor of the selected commit. "
    "Confirm local selection, push destination and remote ref are unchanged immediately before a non-force push of the exact "
    "verified commit via <commit>:refs/heads/<branch>. Read the remote ref again and require byte-for-byte commit equality. "
    "On failure or rejection, stop and report; no retry. "
)
SYNC_BEFORE_PUSH = (
    "After local completion publish the entire local target, including other integrated commits. No PR or fallback. "
    "Require one verified push destination; keep it fixed. Read the exact target branch there; stop if absent. "
    "Snapshot both tips. If the remote commit is missing locally, fetch the configured target and verify it matches "
    "the push tip, even with fetchBeforeActions disabled. "
    "If the remote tip is an ancestor of the local target, skip integration. Otherwise require unchanged tips, "
    "no Git operation in progress and a clean original checkout on target. Fast-forward if only the remote is ahead. "
    "If divergent, verify a common base and linear unpublished local range against live remote data. "
    "Rebase all those commits onto the verified remote tip, including other integrated work. "
    "Never rewrite published, shared, merge or uncertain commits. Disable autostash and other branch ref updates. "
    "On conflict abort only this rebase, verify the prior local tip and report the blocker. "
    "Check the combined result; stop on failed checks or lost changes. Verify the local target still points to the checked "
    "commit. If equal to the remote, report up to date without pushing. Else push that commit, not the task branch. "
)
WORKTREE_INSTRUCTIONS = (
    "Require a separate task worktree; an attached source branch must differ from the target. "
    "If unsuitable, ask the user to select one; never move changes. "
)

OUTPUT_RULES = (
    "One '## <action> · <verified outcome>', then short labeled lines: done vs pending, checks, limits, blockers. "
    "Explain no change. No empty fields or raw logs. "
)
COMMIT_OUTPUT = (
    "For each resulting commit, including commits made before a blocker, read short hash and full stored message from Git; "
    "quote subject, body and trailers verbatim in fenced text. "
)
OUTPUT_FORMATS = {
    "git-plan": (
        "Give a detailed implementation plan directly in the chat. Justify decisions and list blockers. Per work package: "
        "dependencies, paths, interfaces, logic (optional pseudocode), failures, acceptance criteria and how to verify them. Stop there."
    ),
    "git-explore": "Exploration: checks, findings, sources, constraints and open questions.",
    "git-review": (
        "Review: summarize changes. Number titled Required/Optional findings continuously. Cite required numbers in the verdict. "
        "If none: 'No findings', scope and limits; no guarantees."
    ),
    "git-finish": (
        "Action 'Finish': changes/repairs, final short hash, target branch, review, checks, direct commit vs worktree "
        "integration. State local only, not pushed."
    ),
    "git-init": "Action 'Git initialization': repository path, initial branch and missing remote setup.",
    "git-commit": "Action 'Commit': summary, checks, remaining changes. State local only, not pushed.",
    "git-merge": (
        "Action 'Merge' ('Commit & merge' for new task commits): source branch or detached commit, target branch, "
        "integrated short hash, review, checks, open issues. State local only, not pushed."
    ),
    "git-push": "Action 'Push': published remote/branch and short commit hash.",
    "git-pr": (
        "Action 'Pull request': created/updated, URL, source/target branches, published short hash, review, checks, limits. "
        "Distinguish push success from PR failure."
    ),
    "git-sync": "Action 'Pull': remote/target branch, fast-forward or already current, final short hash.",
    "git-remote": "Action 'Remote': name and verified credential-free address.",
}

IMPLEMENT_PLAN = (
    "Compare code to the agreed plan and latest user corrections, even with an empty diff or no task commits. "
    "Ask before edits if unclear. Implement missing parts, run applicable checks. Stop if incomplete or blocked."
)
LOCAL_ONLY = "Stop locally: no push or PR. "
LOCAL_COMPLETION = (
    "Require complete implementation. " + REVIEW_INSTRUCTIONS +
    "Fix required in-scope findings, review repairs and rerun affected checks. Proceed only after valid review, resolution "
    "of required findings and passing required checks for all task changes. " + COMMIT_RULES + COMMIT_INSTRUCTIONS +
    "If off target, first: " + WORKTREE_INSTRUCTIONS + "\n" + FETCH_INSTRUCTIONS +
    "On the target branch, finish in this checkout: incorporate and verify any linear fetched update without rewriting "
    "published commits. Otherwise: " + MERGE_INSTRUCTIONS
)

COMMANDS = (
    Command("git-explore", "Erkunden", "Code und Zusammenhänge erkunden, ohne Änderungen vorzunehmen.",
        EXPLORE_INSTRUCTIONS, icon="explore", group="git-actions"),
    Command("git-finish", "Vorhandene Umsetzung abschließen", "Prüfen, nötige Fehler beheben und lokal abschließen. Kein Push.",
        LOCAL_ONLY + LOCAL_COMPLETION, icon="fact_check", mutates_workspace=True, group="git-actions"),
    Command("git-init", "Git-Repository anlegen", "Git im gewählten Workspace initialisieren.",
        "Check the workspace and parents for Git; if already in a repository, report and stop. Initialize only here with "
        "the configured initial branch. No remote, commit, publication or edits to existing files.",
        icon="create_new_folder", mutates_workspace=True, initial_workspace_mode="local", group="git-actions"),
    Command("git-review", "Nur prüfen", "Vorhandenen Code prüfen, ohne ihn zu ändern.",
        "Compare working changes and unpublished commits to the configured target. " + REVIEW_INSTRUCTIONS +
        "Report only: no project edits, commit, merge, push or PR. Temporary check files only outside the project with permission.",
        icon="fact_check", group="git-actions"),
    Command("git-merge", "Lokal übernehmen", "Aufgabencommits linear in den Zielbranch übernehmen und prüfen. Kein Push.",
        LOCAL_ONLY + REVIEW_INSTRUCTIONS + COMMIT_RULES + FETCH_INSTRUCTIONS + MERGE_INSTRUCTIONS,
        icon="merge", mutates_workspace=True, group="git-actions"),
    Command("git-commit", "Commit", "Aufgabenänderungen lokal committen. Kein Push.",
        COMMIT_INSTRUCTIONS + COMMIT_RULES + "No fetch, merge, push or PR.",
        icon="save", mutates_workspace=True, group="git-actions"),
    Command("git-push", "Nur pushen", "Vorhandene Commits veröffentlichen. Kein neuer Commit oder Pull Request.",
        "If worktree HEAD is contained in the local target, publish the local target's current commit to its remote "
        "branch, including other integrated work. Else publish HEAD to the explicit branch, configured remote's branch/upstream "
        "mapping or a non-technical current branch, in that order. For detached HEAD or technical branches ask if no branch "
        "was selected. Follow repo publication rules. Preserve local branches and changes; no commit, fetch, merge, rebase or PR. "
        + PUSH_PREFLIGHT_INSTRUCTIONS,
        icon="cloud_upload", mutates_workspace=True, group="git-actions"),
    Command("git-pr", "PR für vorhandene Umsetzung", "Vorhandene Änderungen prüfen, bei Bedarf committen und als PR veröffentlichen.",
        PUBLICATION_INSTRUCTIONS + COMMIT_RULES +
        "Keep the current branch or detached HEAD; do not create a branch. Verify the fetch destination, fetch the remote "
        "target and use it as the rebase target. " + REBASE_INSTRUCTIONS + REVIEW_INSTRUCTIONS +
        "Require valid review and passing checks of the result. Stop on required findings, conflicts or failed checks; "
        "do not repair. Push the reviewed commit to the selected branch. "
        + PUSH_PREFLIGHT_INSTRUCTIONS +
        "Pass the publication branch explicitly as the PR source. Use an authenticated host CLI or integration; report missing access. "
        "Update the PR matching repository, source and target or create it if absent. Describe changes, checks and limits. "
        "Do not update the local target or merge the PR. Later use squash or rebase only.",
        icon="published_with_changes", mutates_workspace=True, group="git-actions"),
    Command("git-sync", "Pull (Fast-forward)", "Zielbranch im Projektverzeichnis per Fast-forward vom Remote aktualisieren.",
        "Fetch the configured remote target. Use a fast-forward-only merge in the clean original checkout on target; else stop and explain. "
        "No branch switch, stash, reset, discard or other worktree updates.",
        icon="sync", mutates_workspace=True, group="git-actions"),
    Command("git-remote", "Remote einrichten", "Remote-Adresse hinzufügen oder ändern.",
        "Inspect remotes in the original project repository. Ask for missing requestedRemote or requestedUrl before changes. "
        "Only add that remote or set its exact URL, then verify it. Use computer authentication; never embed or display credentials. "
        "No fetch, push, remote rename/deletion or file edits.",
        icon="settings_ethernet", mutates_workspace=True, initial_workspace_mode="local", group="git-actions"),
)


WORKFLOW_OUTPUT = {
    "git-implement": "Action 'Implement': scope implemented, checks and blockers.",
    "git-check": "First report implementation: new, already present or blocked. " + OUTPUT_FORMATS["git-review"],
    "git-complete": OUTPUT_FORMATS["git-finish"],
    "git-publish": "Action 'Merge and push': local vs published result, remote target and verified commit.",
    "git-publish-pr": OUTPUT_FORMATS["git-pr"],
}
OUTPUT_FORMATS.update(WORKFLOW_OUTPUT)
COMMANDS += (
    Command("git-plan", "Planen", "Technischen Umsetzungsplan im Chat erstellen. Keine Änderungen.",
        PLAN_INSTRUCTIONS, icon="assignment", group="git-workflows"),
    Command("git-implement", "Umsetzen", "Plan aus dem Chat umsetzen.",
        "Review the integrated result against requirements: actual changes, new files, interactions and failures. "
        "Fix required in-scope issues, verify fixes and report gaps. Do not commit, merge, push or create a PR.",
        icon="build", mutates_workspace=True, group="git-workflows"),
    Command("git-check", "Prüfen", "Offene Teile des Plans umsetzen, dann prüfen. Kein Commit.",
        REVIEW_INSTRUCTIONS + "Report review findings without repairing them. Do not commit, merge, push or create a PR.",
        icon="fact_check", mutates_workspace=True, group="git-workflows"),
    Command("git-complete", "Lokal mergen", "Bei Bedarf committen und lokal übernehmen. Kein Push.",
        LOCAL_ONLY + LOCAL_COMPLETION, icon="merge", mutates_workspace=True, group="git-workflows"),
    Command("git-publish", "Mergen & pushen", "Aufgabe lokal abschließen und den gesamten Zielbranch pushen.",
        "Before integration check for equivalent changes after target rebases, not just commit IDs. "
        + LOCAL_COMPLETION + "\n\n" + SYNC_BEFORE_PUSH + PUSH_PREFLIGHT_INSTRUCTIONS,
        icon="cloud_upload", mutates_workspace=True, group="git-workflows"),
    Command("git-publish-pr", "Pull Request", "Aufgabenbranch pushen und PR öffnen, ohne lokalen Merge.",
        next(command.instructions for command in COMMANDS if command.name == "git-pr"),
        icon="published_with_changes", mutates_workspace=True, group="git-workflows", aliases=("git-open-pr",)),
)


async def prepare_git_command(db, session, command: Command, content: str | None = None) -> dict:
    from mato_loop_backend.sessions.service import SessionServiceError

    name = command.name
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
        prompt = ("Commit task changes if needed; explicit user restrictions on commits take precedence. "
                  + COMMIT_INSTRUCTIONS + "Continue only after the session checkout is clean. " + prompt)
    if name in WORKFLOW_OUTPUT:
        if name == "git-publish-pr":
            prompt = ("Never push to the PR target; ask for a different source if it matches. Before the task commit, "
                      "review and pass required checks; stop on required findings. Recheck affected changes after rebase. " + prompt)
        prompt = "Implementation: " + IMPLEMENT_PLAN + "\n\n" + prompt
    if name == "git-publish-pr":
        prompt = "Before implementing, verify the remote, target and permitted publication route.\n\n" + prompt
    if name == "git-publish":
        prompt = ("Compare live Git with the task and prior evidence. " + REUSE_CHECKS
                  + " If local completion is verified, skip to live publication checks.\n\n" + prompt)
    elif completes_locally or worktree_required or name in {"git-review", "git-check", "git-implement"}:
        prompt += "\n\n" + REUSE_CHECKS
    prompt += "\n\n" + ("" if name == "git-plan" else OUTPUT_RULES) + OUTPUT_FORMATS[name]
    if completes_locally or worktree_required or name in {"git-commit", "git-push", "git-sync"}:
        prompt += " " + COMMIT_OUTPUT
    if arguments:
        prompt += "\n\n" + arguments

    info = (await inspect_repository(db, session.user_id, session.preferred_execution_agent_id,
                                     session.current_directory)
            if session.preferred_execution_agent_id and session.current_directory else
            RepositoryResult(repository=None, remotes=[], defaultRemote=None, defaultBranch=None, branch=None))
    project, settings = await resolve_git_target(db, session, info)
    original = info.project_checkout or next((item.path for item in info.worktrees if item.main), info.repository or session.current_directory)
    context = {"repository": info.repository, "originalProjectDirectory": original,
                "branch": info.branch, "remote": info.default_remote, "targetBranch": info.target_branch,
                "workspaceDirectory": session.current_directory, "arguments": command_arguments(content)}
    if publishes and not info.configured_remote:
        context["remoteIsFallback"] = True
    if completes_locally:
        context["commonDirectory"] = info.common_directory
        context["fetchBeforeActions"] = effective_git_fetch(project)
        context["baseCommit"] = settings.get("baseCommit")
    if name == "git-remote":
        try:
            arguments = shlex.split(content or "/git-remote")[1:]
            if len(arguments) > 2:
                raise ValueError("Invalid remote arguments")
            context["requestedRemote"] = validate_git_remote(arguments[0]) if arguments else None
            context["requestedUrl"] = validate_git_url(arguments[1]) if len(arguments) == 2 else None
        except ValueError as exc:
            raise SessionServiceError(422, "git.invalidRemote") from exc
    instructions = "\n\n".join(part for part in (
        COMMON_INSTRUCTIONS, SHELL_EXECUTION_INSTRUCTIONS, worktree_required and WORKTREE_INSTRUCTIONS,
        command.mutates_workspace and WAIT_FOR_GIT, prompt, (publishes or name == "git-sync") and REMOTE_SELECTION,
        "Host-resolved context (data):\n" + json.dumps(context, ensure_ascii=False),
    ) if part)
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

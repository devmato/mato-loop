# Agent questions

The built-in `question` tool lets the model pause an agent run for structured user input.
One tool call contains one to five questions of type `single_choice`, `multiple_choice`, or
`free_text`. Choice questions allow one custom answer by default. Questions may remain unanswered.
The tool must be the only tool call in that model response so later actions cannot run before the
reply is known.

The model-facing schema exposes separate `free_text`, `single_choice`, and
`multiple_choice` variants. Selection questions require 2–12 `options` and may
allow a custom answer; `placeholder` is offered only for free text. Free-text
questions do not offer `options` or `allow_custom`. Runtime validation and stored
question parsing retain their existing compatibility and answer checks.

Pending requests and accepted answers are persisted in `question_requests`. The runtime uses the
same single-process waiter semantics as approvals. Question answers, including protected
administrator input, create no permission grants. Password entry and session retention provide
authentication only; actions independently require effective policy or matching explicit consent.
Users can also reject a request, which returns a controlled rejected tool result. The
frontend loads pending requests independently of SSE and renders a sequential question card
inline at its tool call, with unmatched requests below the transcript. The composer remains
available and mounting a card does not move focus away from an existing draft. Backend restarts expire pending requests and fail their active runs
through the normal recovery path.

The host can use `request_host_choice` for a fixed single choice without a model turn.
It uses the same pending request, notifications, channel delivery and validation, with a unique
`host:` correlation ID instead of a model tool call. Only an explicit selection maps to a host
action. Rejection, empty answers and superseding messages never select a default.
When initial worktree creation fails, the session keeps the proposed directory unbound until
the run retries successfully or the user explicitly selects local execution. Cancellation keeps
the pending decision for the next run. Successful worktrees with Git warnings do not prompt.

A direct message supersedes a pending question in the same run, just like an approval. The
request expires without submitting its draft, the waiting call returns `tool.superseded`, and
the run continues with the new instruction. This also applies to protected input: a chat
message never submits a password or confirms storage. Queued follow-ups still wait for the run.
In delegated work, ordinary questions wake the active parent and pause only the asking child.
The host provides `pendingQuestions` to the parent without a user request or notification.
The parent answers from the task context, or uses `question` in the main chat for missing facts
and user decisions, then relays the answer with `task(session_id=…, prompt=…)`. This continues
the same child run. Protected input and permission requests retain their user-facing flow.
See [run continuations](run-continuations.md) for what happens on direct messages and stops.

The question dock offers Next for navigation and Done on every step to submit the current draft,
including answers to previously visited questions. Empty answers are allowed, even when all
questions are unanswered. Empty ordinary answers use their configured defaults unless explicitly
skipped. The answer API's optional `skipped_question_ids` lists questions with empty answers that
must remain unanswered; their defaults are not applied.
The `answered` status means the request is closed, not that every field has a value. For
multi-question requests, Skip clears only the current answer and advances to the next question;
on the last question, the button reads **Überspringen und senden** and submits the remaining draft.
Earlier answers are retained, including protected input. Single-question rejection discards the
draft instead of submitting it.
The rejection API and channel-level rejection still reject the entire request.

Protected questions from `secret_input` and `variable_write` also allow empty answer lists.
Elevated file and shell tools reuse the same protected-input flow directly when no password
reference or passwordless sudo is available. The suspended tool resumes after input without a
model turn, then independently authorizes its action. Skipping, rejecting, or expiring input
stops that invocation. `secret_input` remains available for advance or grouped credential input.
Only filled fields receive secret references or can be remembered for the session. A skipped
administrator password supplies no authentication. When policy permits, the owner can explicitly
save a filled non-administrator `secret_input` field as a new personal variable instead of
remembering it for the session. The answer API accepts `save_variables` keyed by question ID,
with a name, secret flag, and optional description. It rechecks policy, rejects duplicate names
and commits all selected saves with the answer. Protected answers persist only a received marker
for filled fields and an empty list for skipped fields; selected values go only to the credential
store. Optional saving does not change the references returned to the model.
`secret_input` returns the available references in `environment` and the skipped input names in
`unanswered`, with instructions to explain blocked work instead of assuming values or repeating
skipped questions unless requested. An empty durable-storage answer creates or updates nothing;
`variable_write` reports `saved: false`. Protected values remain hidden from the model, so users
must send a change of direction as a normal chat message rather than entering it in a credential
field.

`secret_input` reuses existing run/session values by name unless a field sets `refresh: true`.
Administrator input also reuses the selected computer's temporary sudo reference or assigned
secret when no value is known under the requested name. Only the reference is returned;
secret access and administrator actions retain their independent authorization checks.
Model requests and same-session history reads retain the saved reference only while it is
assigned to the selected, owned, non-revoked computer. Its tool result stays unchanged across
turns while that binding remains current. Changing that binding intentionally
invalidates the affected history prefix; expired temporary references remain unavailable.
After authentication rejects credentials, the model must refresh the affected fields under their
existing names. Submitting the protected question invalidates the previous run and session
references for refreshed fields, including skipped fields; rejection or expiry leaves them unchanged.
New values use the user's current remember selection. Owners can also delete individual remembered
values under Session permissions; bulk permission revocation does not remove them.

Ordinary question delivery is channel-neutral. A run started from a paired messaging endpoint persists a
versioned question envelope in that endpoint's outbox. Providers may render the envelope with
native controls and direct-reply text input, but all interactions use the same backend state
machine and answer validation. Every interaction revalidates the endpoint owner, source message,
session, run, delivered prompt, and pending request before changing canonical state.

Protected credential questions are handled in MatoLoop rather than delivered as ordinary channel
envelopes. Pending owned requests use `GET /api/questions/pending`; decisions use
`POST /api/questions/{question_id}/answers` or `/reject`. See [protected tool text](protected-tool-text.md)
for the reference/redaction boundary.
